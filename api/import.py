#!/usr/bin/env python3
"""
Touchline: live roster importer  (Vercel Python serverless function)
===========================================================================
GET /api/import?url=<official NCAA roster URL>

Fetches the REAL athletics page + the school's Sidearm stats API and returns a
normalized player profile: bio, headshot, jersey, and full career statistics.
Nothing is invented. Fields a public roster does not publish (GPA, conference,
division, mascot, major when absent) come back blank for staff to complete —
we never fabricate them.

Two HTTP requests only (roster HTML + one stats call) so we stay well inside
the function timeout. Pure standard library, no third-party dependencies.
"""
import re, json, html, time, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler

UA = "TouchlineBot/1.0 (player-profile importer)"

SPORT_CODE = {
    "mens-soccer": "msoc", "womens-soccer": "wsoc",
    "mens-basketball": "mbball", "womens-basketball": "wbball",
    "field-hockey": "fh", "baseball": "bsb", "softball": "sball",
    "mens-lacrosse": "mlax", "womens-lacrosse": "wlax",
    "mens-ice-hockey": "mihky", "womens-ice-hockey": "wihky",
    "mens-volleyball": "mvb", "womens-volleyball": "wvb", "football": "football",
}
SPORT_LABEL = {"msoc": "Men's Soccer", "wsoc": "Women's Soccer"}


# --------------------------------------------------------------- helpers ---
def clean(x):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", x or ""))).strip()

def num(x):
    try:
        return int(x)
    except Exception:
        try:
            return float(x)
        except Exception:
            return 0

def pct3(a, b):
    return f"{a/b:.3f}".lstrip("0") if b else ".000"

def commas(n):
    return f"{int(n):,}"

def fetch(url, timeout=9, attempts=3):
    """Fetch a roster page, retrying on the slow first response.

    Athletics sites are often cold behind a CDN and the first request can take
    longer than a single serverless invocation should wait. One long timeout
    burns the whole budget on a request that may never land, so this uses a
    shorter timeout and tries again instead.
    """
    last = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "*/*",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # timeout, reset connection, transient 5xx
            last = e
            if attempt + 1 < attempts:
                time.sleep(0.6 * (attempt + 1))
    raise last


# ------------------------------------------------------------ url + meta ---
def parse_url(url):
    u = urllib.parse.urlparse(url)
    m = re.search(r"/sports/([a-z0-9-]+)/roster/([a-z0-9.-]+)/(\d+)", u.path)
    if not m:
        raise ValueError("not a roster URL")
    return {"base": f"{u.scheme or 'https'}://{u.netloc}", "host": u.netloc,
            "sport_segment": m.group(1), "slug": m.group(2), "rp_id": int(m.group(3))}

def meta_content(h, key):
    m = (re.search(r'(?:property|name)="' + re.escape(key) + r'"[^>]*content="([^"]*)"', h)
         or re.search(r'content="([^"]*)"[^>]*(?:property|name)="' + re.escape(key) + r'"', h))
    return html.unescape(m.group(1)).strip() if m else None

def pick_name(h, slug, *extra):
    """The player's name from the page, checked against the link's slug so a
    site name in <title> ("Pomona Pitzer Athletics") can never become a
    player's name. Falls back to the slug itself."""
    sl = re.sub(r"[^a-z]", " ", (slug or "").lower()).split()
    cands = list(extra)
    for key in ("og:title", "twitter:title"):
        v = meta_content(h, key)
        if v: cands.append(v.split(" - ")[0])
    for t in re.findall(r"<title>(.*?)</title>", h, re.S):
        cands.append(clean(t).split(" - ")[0])
    for c in cands:
        c = clean(c or "")
        toks = re.sub(r"[^a-z]", " ", c.lower()).split()
        if c and sl and sum(1 for t in toks if t in sl) >= min(2, len(sl)):
            return c
    return " ".join(w.capitalize() for w in (slug or "").replace("_", "-").split("-") if w)

def school_name(h, host):
    return (meta_content(h, "og:site_name")
            or (clean(re.search(r"<title>(.*?)</title>", h, re.S).group(1)).split(" - ")[-1]
                if re.search(r"<title>", h) else None)
            or host.replace("www.", ""))

def sport_path(parts, h):
    m = re.search(r'"path"\s*:\s*"([a-z]{2,10})"', h)
    return m.group(1) if m else SPORT_CODE.get(parts["sport_segment"], parts["sport_segment"])

def scrape_bio(h):
    t = re.sub(r">\s+<", "><", h)
    d = {}
    for lbl, val in re.findall(r"<dt>([^<]{1,30})</dt><dd>(.*?)</dd>", t):
        d.setdefault(clean(lbl).rstrip(":"), clean(val))
    for lbl, val in re.findall(r'field-label">([^<]{1,30})</span><span>([^<]{1,60})</span>', t):
        d.setdefault(clean(lbl).rstrip(":"), clean(val))
    for blk in re.findall(r"ranked-field-label-value[^>]*>(.*?)</li>", t, re.S):
        m = re.match(r"([A-Za-z ]+):\s*(.+)", clean(blk))
        if m:
            d.setdefault(m.group(1).strip(), m.group(2).strip())
    return d

def find_photo(h, slug, name=""):
    """Real headshot only — match the athlete's name/slug or an explicit headshot
    file. Never return a generic team/logo placeholder."""
    last = slug.split("-")[-1].lower()
    first = slug.split("-")[0].lower()
    urls = re.findall(r'(https?://[^"\'\s)]+?\.(?:jpg|jpeg|png|webp)(?:\?[^"\'\s)]*)?)', h)
    def score(u):
        lu = u.lower()
        s = 0
        if "headshot" in lu: s += 3
        if last and last in lu: s += 3
        if first and first in lu: s += 1
        if "/images/" in lu or "/roster" in lu: s += 1
        if any(b in lu for b in ("logo", "sprite", "placeholder", "default", "icon")): s -= 5
        return s
    # The file must carry the surname (the longest name token), or every name
    # token. A first-name-only match can be a teammate's headshot.
    toks = [t for t in slug.lower().split("-") if t]
    # Surname from the page's own name ("Geoffrey Halpern" -> halpern); slugs
    # can be first-last or last-first, so they can't be trusted for order.
    sur = re.sub(r"[^a-z]", "", (name.split()[-1] if name.split() else "").lower())
    key = sur if sur and sur in slug.lower().replace("-", "") else (max(toks, key=len) if toks else "")
    def is_theirs(u):
        lu = u.lower()
        return (key and key in lu) or (toks and all(t in lu for t in toks))
    ranked = [u for u in sorted(set(urls), key=score, reverse=True) if is_theirs(u)]
    if ranked and score(ranked[0]) >= 3:
        return ranked[0]
    # Some schools name headshots by number ("18.png"). On a player page the
    # share image (og:image) is that player's photo; the site default lives in
    # /images/logos or /images/setup, so only accept an uploaded /images/<year>/ file.
    og = meta_content(h, "og:image") or ""
    if re.search(r"/images/20\d\d/", og) and not any(b in og.lower() for b in ("logo", "default", "placeholder", "setup")):
        return og
    return None


# ----------------------------------------------------------- stats build ---
def line_and_pos(bio_pos, cs_pos, is_gk):
    if is_gk:
        return "GK", "Goalkeeper"
    p = (bio_pos or cs_pos or "").strip().lower()
    if p.startswith("d") or "back" in p: return "DF", "Defender"
    if p.startswith("f") or "forward" in p or "striker" in p: return "FW", "Forward"
    if p.startswith("m") or "mid" in p: return "MF", "Midfielder"
    return "MF", clean(bio_pos) or "Midfielder"

def build_stats(cs, years, highs):
    """cs = career_stats rows (newest first from API). Returns front-end shape."""
    seasons, tot = [], {k: 0 for k in
        ["gp", "gs", "min", "g", "a", "pts", "sh", "sog", "gw", "gt", "first",
         "unassist", "fouls", "yellow", "red"]}
    rows = []
    for i, r in enumerate(cs):
        s = r.get("shot_stats", {}) or {}
        g = r.get("goal_stats", {}) or {}
        p = r.get("penalty_stats", {}) or {}
        gp, gs = num(r.get("gp")), num(r.get("gs"))
        goals, asts = num(s.get("goals")), num(s.get("assists"))
        pts = num(s.get("points")) or goals * 2 + asts
        sh, sog = num(s.get("shots")), num(s.get("shots_on_goal"))
        gw, mn = num(g.get("game_winning")), num(r.get("min"))
        yr = years[i] if i < len(years) else ""
        rows.append([str(yr), gp, gs, goals, asts, pts, sh, pct3(goals, sh),
                     sog, pct3(sog, sh), str(gw),
                     f'{num(s.get("penalty_kick_goals"))}-{num(s.get("penalty_kick_attempts"))}',
                     commas(mn)])
        tot["gp"] += gp; tot["gs"] += gs; tot["min"] += mn
        tot["g"] += goals; tot["a"] += asts; tot["pts"] += pts
        tot["sh"] += sh; tot["sog"] += sog; tot["gw"] += gw
        tot["gt"] += num(g.get("game_tying")); tot["first"] += num(g.get("first"))
        tot["unassist"] += num(g.get("unassisted"))
        tot["fouls"] += num(p.get("fouls")); tot["yellow"] += num(p.get("yellow_cards"))
        tot["red"] += num(p.get("red_cards"))
    gp = tot["gp"] or 1
    career = rows  # newest-first, matches the site's table
    tot_row = ["Career", tot["gp"], tot["gs"], tot["g"], tot["a"], tot["pts"],
               tot["sh"], pct3(tot["g"], tot["sh"]), tot["sog"],
               pct3(tot["sog"], tot["sh"]), str(tot["gw"]), "0-0", commas(tot["min"])]
    strip = [[str(tot["gp"]), "GP"], [str(tot["g"]), "Goals"],
             [str(tot["a"]), "Assists"], [str(tot["pts"]), "Points"],
             [commas(tot["min"]), "Min"]]
    extras = {
        "pg": [["Shots / G", f'{tot["sh"]/gp:.2f}'], ["Goals / G", f'{tot["g"]/gp:.2f}'],
               ["Assists / G", f'{tot["a"]/gp:.2f}'], ["Points / G", f'{tot["pts"]/gp:.2f}']],
        "goals": [["Game-winning", str(tot["gw"])], ["First goals", str(tot["first"])],
                  ["Unassisted", str(tot["unassist"])], ["Game-tying", str(tot["gt"])]],
        "disc": [["Fouls", str(tot["fouls"])], ["Yellow cards", str(tot["yellow"])],
                 ["Red cards", str(tot["red"])]],
    }
    hi = [[h["stat"], str(h["value"]), h.get("context", "")] for h in highs] or None
    return {"strip": strip, "career": career, "tot": tot_row, "extras": extras, "highs": hi}

def build_keeper(cs):
    T = {"gp": 0, "saves": 0, "ga": 0, "so": 0, "min": 0}
    for r in cs:
        gk = r.get("goalie_stats", {}) or {}
        T["gp"] += num(r.get("gp")); T["saves"] += num(gk.get("saves"))
        T["ga"] += num(gk.get("goals_allowed")); T["so"] += num(gk.get("shutouts"))
        T["min"] += num(r.get("min"))
    svp = pct3(T["saves"], T["saves"] + T["ga"])
    gaa = f'{(T["ga"] * 90 / T["min"]):.2f}' if T["min"] else "0.00"
    strip = [[str(T["gp"]), "GP"], [str(T["saves"]), "Saves"], [svp, "SV%"],
             [str(T["so"]), "Shutouts"], [gaa, "GAA"]]
    return {"strip": strip, "career": [], "tot": None, "extras": None, "highs": None}

def current_highs(season_stats):
    foot = {}
    for x in season_stats.get("game_by_game_stats", []):
        if x.get("is_a_footer_stat"):
            foot = x
            break
    out = []
    for label, key in [("Goals", "max_goals"), ("Assists", "max_assists"),
                       ("Shots", "max_shots"), ("Minutes", "max_minutes_played")]:
        v = foot.get(key)
        if v not in (None, "", "0"):
            ctx = clean(foot.get(f"{key}_opponent") or "")
            date = foot.get(f"{key}_date")
            ctx = (ctx + (f" ({date})" if date else "")).strip() or "single match"
            out.append({"stat": label, "value": v, "context": ctx})
    return out


# --------------------------------------------------------------- profile ---
def build(url):
    parts = parse_url(url)
    page = fetch(url)
    path = sport_path(parts, page)
    bio = scrape_bio(page)
    school = school_name(page, parts["host"])
    tname = pick_name(page, parts["slug"], bio.get("_name") or "")
    photo = find_photo(page, parts["slug"], clean(bio.get("_name") or "") or tname)

    # season years from the classic season picker; else infer
    lo, hi = 2000, 2027
    dyears = sorted({int(y) for y in re.findall(r"stats-season\s+(\d{4})", page)
                     if lo <= int(y) <= hi}, reverse=True)
    cur_year = dyears[0] if dyears else 2025

    # The stats feed is a separate service; some schools' feeds error for a
    # given year. Try this season and last, and if both fail keep the bio and
    # photo (stats left blank) rather than failing the whole import.
    data, stats_failed = {}, False
    for yr in (cur_year, cur_year - 1):
        q = urllib.parse.urlencode({"type": "visual-stats", "rp_id": parts["rp_id"],
                                    "path": path, "year": yr, "player_id": 0})
        try:
            data = json.loads(fetch(f'{parts["base"]}/services/responsive-roster-bio.ashx?{q}', attempts=2))
            break
        except Exception:
            stats_failed = True
    else:
        data = {}
    stats = data.get("stats") or {}
    cs = stats.get("career_stats") or []
    season_stats = stats.get("season_stats") or {}

    years = dyears if len(dyears) >= len(cs) else [cur_year - i for i in range(len(cs))]
    is_gk = any(num(r.get("is_goalie")) for r in cs) or \
            (bio.get("Position", "").strip().lower() in ("gk", "goalkeeper", "g"))
    line, pos = line_and_pos(bio.get("Position"), (cs[0].get("position") if cs else ""), is_gk)

    stat = build_keeper(cs) if is_gk else build_stats(cs, years, current_highs(season_stats))
    jersey = next((r.get("uniform") for r in cs if r.get("uniform")), "") or ""

    name = tname
    missing = [f for f, v in [("major", bio.get("Major")), ("GPA", None)] if not v]
    if not cs and stats_failed:
        missing.append("stats (the school's stats feed did not respond)")

    return {
        "ok": True,
        "name": name,
        "sport": path if path in SPORT_LABEL else ("wsoc" if "women" in parts["sport_segment"] else "msoc"),
        "line": line, "pos": pos, "num": str(jersey),
        "ht": bio.get("Height") or "", "wt": bio.get("Weight") or "",
        "school": school, "home": bio.get("Hometown") or "",
        "high_school": bio.get("High School") or bio.get("Highschool") or "",
        "major": bio.get("Major") or "", "cls": bio.get("Class") or "",
        "photo": photo or "",
        "strip": stat["strip"], "career": stat["career"], "tot": stat["tot"],
        "extras": stat["extras"], "highs": stat["highs"],
        "seasons_covered": [y for y in years if y],
        "source": {"school": school, "url": url, "sport": path},
        "not_published": missing,   # honest: fields the public roster does not carry
    }



# ------------------------------------------- other roster platforms ---
# Sidearm is most schools, but not all. PrestoSports (many D2/D3, NJCAA and
# U SPORTS sites) and WMT Digital (some D1) publish the same facts in a
# different shape. Each parser reads only what the page shows; anything the
# page does not carry comes back blank.
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

def fetch_page(url, timeout=9, attempts=3):
    """Like fetch() but with a browser UA, and returns (html, final_url)."""
    last = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "replace"), r.geturl()
        except Exception as e:
            last = e
            if attempt + 1 < attempts:
                time.sleep(0.6 * (attempt + 1))
    raise last

def tables(h):
    out = []
    for tb in re.findall(r"<table.*?</table>", h, re.S):
        rows = [[clean(c) for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", r, re.S)]
                for r in re.findall(r"<tr.*?</tr>", tb, re.S)]
        rows = [r for r in rows if r]
        if rows:
            out.append(rows)
    return out

SEASON = re.compile(r"^(\d{4}(?:-\d{2})?)$")

def season_rows(tbls, need):
    """First table whose header has every column in `need` and whose rows are
    seasons. Returns (header, {season: {col: value}}, total_row|None)."""
    for t in tbls:
        hdr = [c.lower().replace(" ", "") for c in t[0]]
        if not all(n in hdr for n in need):
            continue
        seasons, total = {}, None
        for r in t[1:]:
            lab = r[0].split(",")[0].strip()
            # WMT puts Season then Team; Presto puts Season first
            if SEASON.match(lab):
                seasons.setdefault(lab, {}).update(dict(zip(hdr, r)))
            elif lab.lower() in ("total", "career", "totals"):
                total = dict(zip(hdr, r))
        if seasons:
            return hdr, seasons, total
    return None, {}, None

def nz(v):
    v = (v or "").replace(",", "").strip()
    return 0 if v in ("", "-", "—") else num(v)

def min_val(v):
    v = (v or "").strip()
    if ":" in v:
        return nz(v.split(":")[0])
    return nz(v)

def outfield_from(base, shoot, misc):
    """Merge per-season dicts into the site's career shape (newest first)."""
    yrs = sorted(set(base) | set(shoot), reverse=True)
    T = {k: 0 for k in ["gp", "gs", "g", "a", "pts", "sh", "sog", "gw", "min"]}
    rows = []
    for y in yrs:
        b, s, m = base.get(y, {}), shoot.get(y, {}), misc.get(y, {})
        allv = {**m, **s, **b}
        gp, gs, g, a = nz(allv.get("gp")), nz(allv.get("gs")), nz(allv.get("g")), nz(allv.get("a"))
        pts = nz(allv.get("pts")) or g * 2 + a
        sh, sog, gw = nz(allv.get("sh")), nz(allv.get("sog")), nz(allv.get("gw"))
        pk = (allv.get("pk-att") or allv.get("pk") or "0-0").replace(" ", "")
        mn = min_val(allv.get("min"))
        rows.append([y, gp, gs, g, a, pts, sh, pct3(g, sh), sog, pct3(sog, sh), str(gw), pk,
                     commas(mn) if mn else "—"])
        for k, v in [("gp", gp), ("gs", gs), ("g", g), ("a", a), ("pts", pts), ("sh", sh),
                     ("sog", sog), ("gw", gw), ("min", mn)]:
            T[k] += v
    gp = T["gp"] or 1
    tot = ["Career", T["gp"], T["gs"], T["g"], T["a"], T["pts"], T["sh"], pct3(T["g"], T["sh"]),
           T["sog"], pct3(T["sog"], T["sh"]), str(T["gw"]), "0-0", commas(T["min"]) if T["min"] else "—"]
    strip = [[str(T["gp"]), "GP"], [str(T["g"]), "Goals"], [str(T["a"]), "Assists"],
             [str(T["pts"]), "Points"], [commas(T["min"]) if T["min"] else "—", "Min"]]
    extras = {"pg": [["Shots / G", f'{T["sh"]/gp:.2f}'], ["Goals / G", f'{T["g"]/gp:.2f}'],
                     ["Assists / G", f'{T["a"]/gp:.2f}'], ["Points / G", f'{T["pts"]/gp:.2f}']],
              "goals": [["Game-winning", str(T["gw"])]], "disc": []}
    return {"strip": strip, "career": rows, "tot": tot, "extras": extras, "highs": None,
            "years": [int(y[:4]) for y in yrs]}

def keeper_from(gk):
    T = {"gp": 0, "sv": 0, "ga": 0, "so": 0, "min": 0}
    for y, r in gk.items():
        T["gp"] += nz(r.get("gp")); T["sv"] += nz(r.get("sv") or r.get("saves"))
        T["ga"] += nz(r.get("ga")); T["min"] += min_val(r.get("min"))
        T["so"] += nz((r.get("shutouts") or r.get("sho") or "0").split("/")[0])
    gaa = f'{(T["ga"] * 90 / T["min"]):.2f}' if T["min"] else "—"
    strip = [[str(T["gp"]), "GP"], [str(T["sv"]), "Saves"], [pct3(T["sv"], T["sv"] + T["ga"]), "SV%"],
             [str(T["so"]), "Shutouts"], [gaa, "GAA"]]
    return {"strip": strip, "career": [], "tot": None, "extras": None, "highs": None,
            "years": sorted({int(y[:4]) for y in gk}, reverse=True)}

def best_photo(h, base, name):
    last = (name.split()[-1] if name else "").lower()
    cands = re.findall(r'(?:src|data-src)="([^"]+?\.(?:jpg|jpeg|png|webp)[^"]*)"', h, re.I)
    for c in cands:
        lc = c.lower()
        if last and last in lc and not any(b in lc for b in ("logo", "default", "placeholder")):
            return urllib.parse.urljoin(base + "/", html.unescape(c))
    return ""

def pos_line(p, is_gk):
    return line_and_pos(p, "", is_gk)

def result(name, sport, pos_raw, bio, school, photo, num_, stat, url, is_gk):
    line, pos = pos_line(pos_raw, is_gk)
    major = bio.get("Major") or ""
    return {
        "ok": True, "name": name, "sport": sport, "line": line, "pos": pos, "num": str(num_ or ""),
        "ht": bio.get("Height") or bio.get("Ht.") or "", "wt": bio.get("Weight") or "",
        "school": school, "home": bio.get("Hometown") or "",
        "high_school": bio.get("High School") or "", "major": major,
        "cls": bio.get("Year") or bio.get("Class") or bio.get("Academic Year") or "",
        "photo": photo or "",
        "strip": stat["strip"], "career": stat["career"], "tot": stat["tot"],
        "extras": stat["extras"], "highs": stat["highs"],
        "seasons_covered": stat.get("years", []),
        "source": {"school": school, "url": url, "sport": sport},
        "not_published": [f for f, v in [("major", major), ("GPA", None)] if not v],
    }

def build_presto(url, m):
    h, _ = fetch_page(url)
    code = m.group(1)
    sport = code if code in SPORT_LABEL else ("wsoc" if code.startswith("w") else "msoc")
    title = clean((re.search(r"<title>(.*?)</title>", h, re.S) or [None, ""])[1] if re.search(r"<title>", h) else "")
    bits = [b.strip() for b in title.split(" - ") if b.strip()]
    sp = m.group(3).split("_")
    name = pick_name(h, "-".join(sp[:2]) if len(sp) > 1 else sp[0], bits[0] if bits else "")
    school = re.sub(r"\s+Athletics$", "", bits[1]) if len(bits) > 1 else urllib.parse.urlparse(url).netloc
    flat = clean(re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S))
    bio = {}
    labels = ["Height", "Weight", "Hometown", "Position", "Year", "Class", "High School",
              "Major", "Previous School", "Hometown/High School"]
    lab_re = "|".join(re.escape(l) for l in labels)
    for lab, val in re.findall(r"(" + lab_re + r"):\s*(.+?)(?=\s+(?:" + lab_re + r"):|\s+g\s+\d|\s+Bio\b|\s+Player Profile)", flat):
        bio.setdefault(lab, val.strip())
    tb = tables(h)
    _, gk, _ = season_rows(tb, ["gp", "ga", "sv"])
    is_gk = bool(gk) or bio.get("Position", "").lower().startswith(("gk", "goal"))
    if is_gk and gk:
        stat = keeper_from(gk)
    else:
        _, base, _ = season_rows(tb, ["gp", "gs", "g", "a", "pts"])
        _, shoot, _ = season_rows(tb, ["gp", "sh", "sog"])
        _, misc, _ = season_rows(tb, ["gp", "gw"])
        stat = outfield_from(base, shoot, misc)
    jm = re.search(r'class="[^"]*\bnumber\b[^"]*"[^>]*>\s*#?(\d{1,2})\s*<', h)
    photo = best_photo(h, f"https://{urllib.parse.urlparse(url).netloc}", name)
    return result(name, sport, bio.get("Position", ""), bio, school, photo, jm.group(1) if jm else "", stat, url, is_gk)

def build_wmt(url, m):
    h, _ = fetch_page(url)
    seg = m.group(1)
    sport = SPORT_CODE.get(seg, "wsoc" if "women" in seg else "msoc")
    title = clean(re.search(r"<title>(.*?)</title>", h, re.S).group(1)) if re.search(r"<title>", h) else ""
    bits = [b.strip() for b in title.split(" - ") if b.strip()]
    name = pick_name(h, m.group(2), bits[0] if bits else "")
    school = re.sub(r"\s+(Official Athletics? (Web)?[Ss]ite|Athletics)$", "", bits[2]).strip() if len(bits) > 2 else urllib.parse.urlparse(url).netloc
    bio = {}
    for lab, val in re.findall(r'profile-fields-item__label">([^<]*)</small><span class="profile-fields-item__value">([^<]*)', h):
        bio.setdefault(html.unescape(lab).strip().rstrip(".").replace("Pos", "Position"), html.unescape(val).strip())
    jm = re.search(r'"jersey_number"\s*:\s*"?(\d{1,2})', h)
    og = meta_content(h, "og:image") or ""
    photo = og if "imgproxy" in og and "logo" not in og.lower() else ""
    flat = h.replace("\\u002F", "/")
    sm = re.search(r"https://wmt\.games/([a-z0-9-]+)/stats/roster/(\d+)", flat)
    stat, is_gk = None, bio.get("Position", "").upper() in ("GK", "G", "GOALKEEPER")
    if sm:
        try:
            sh, _ = fetch_page(f"https://wmt.games/{sm.group(1)}/stats/roster/{sm.group(2)}")
            tb = tables(sh)
            _, gk, _ = season_rows(tb, ["gp", "ga", "sv"])
            if gk and is_gk:
                stat = keeper_from(gk)
            else:
                _, base, _ = season_rows(tb, ["gp", "gs", "g", "a", "pts"])
                stat = outfield_from(base, {}, {})
        except Exception:
            stat = None
    if not stat:
        stat = {"strip": [], "career": [], "tot": None, "extras": None, "highs": None, "years": []}
    return result(name, sport, bio.get("Position", ""), bio, school, photo, jm.group(1) if jm else "", stat, url, is_gk)

PRESTO = re.compile(r"/sports/([a-z]+)/(\d{4}-\d{2})/bios/([a-z0-9_-]+)")
WMT = re.compile(r"/sports/([a-z0-9-]+)/roster/player/([a-z0-9.-]+)")

def route(url, _redirected=False):
    """Return ('sidearm', url) / ('presto', match) / ('wmt', match), resolving
    Sidearm's old roster.aspx?rp_id= links to their canonical form."""
    u = urllib.parse.urlparse(url)
    if u.path.lower().endswith("roster.aspx") and "rp_id" in u.query:
        _, final = fetch_page(url)
        url = final
        u = urllib.parse.urlparse(url)
    sm = re.search(r"/sports/([a-z0-9-]+)/roster/[a-z0-9.-]+/\d+", u.path)
    if sm:
        # Short sport paths like /sports/soccer/ redirect to the gendered one;
        # follow that first so the stats call gets the right sport.
        if sm.group(1) not in SPORT_CODE:
            try:
                _, url = fetch_page(url)
            except Exception:
                pass
        return "sidearm", url
    m = PRESTO.search(u.path)
    if m: return "presto", (url, m)
    m = WMT.search(u.path)
    if m: return "wmt", (url, m)
    # Short or old links (e.g. virginiasports.com/player/name/) redirect to a
    # full profile page. Follow the redirect once and try again.
    if not _redirected:
        try:
            _, final = fetch_page(url)
        except Exception:
            final = url
        if final != url:
            return route(final, True)
    raise ValueError("not a roster URL")


# NCAA division by athletics domain, from the NCAA member directory
# (web3.ncaa.org/directory, academic year 2027). Non-NCAA schools (U SPORTS,
# NJCAA, NAIA) are not in it and come back blank rather than guessed.
NCAA_DIV = json.loads(r'''{"acusports.com":1,"acu.edu":1,"asugrizzlies.com":2,"adams.edu":2,"aupanthers.com":2,"adelphi.edu":2,"adrianbulldogs.com":3,"adrian.edu":3,"ascscotties.com":3,"agnesscott.edu":3,"gozips.com":1,"uakron.edu":1,"rolltide.com":1,"ua.edu":1,"aamusports.com":1,"aamu.edu":1,"uahchargers.com":2,"uah.edu":2,"bamastatesports.com":1,"alasu.edu":1,"uabsports.com":1,"uab.edu":1,"goseawolves.com":2,"uaa.alaska.edu":2,"alaskananooks.com":2,"uaf.edu":2,"ualbanysports.com":1,"albany.edu":1,"asugoldenrams.com":2,"asurams.edu":2,"albertusfalcons.com":3,"albertus.edu":3,"gobrits.com":3,"albion.edu":3,"albrightathletics.com":3,"albright.edu":3,"alcornsports.com":1,"alcorn.edu":1,"alfredstateathletics.com":3,"alfredstate.edu":3,"gosaxons.com":3,"alfred.edu":3,"alleghenygators.com":3,"allegheny.edu":3,"auyellowjackets.com":2,"allenuniversity.edu":2,"almascots.com":3,"alma.edu":3,"athletics.alvernia.edu":3,"alvernia.edu":3,"athletics.alverno.edu":3,"alverno.edu":3,"aicyellowjackets.com":2,"aic.edu":2,"aueagles.com":1,"american.edu":1,"athletics.amherst.edu":3,"amherst.edu":3,"athletics.anderson.edu":3,"anderson.edu":3,"autrojans.com":2,"andersonuniversity.edu":2,"angelosports.com":2,"angelo.edu":2,"appstatesports.com":1,"appstate.edu":1,"arcadiaknights.com":3,"arcadia.edu":3,"arizonawildcats.com":1,"arizona.edu":1,"sundevils.com":1,"asu.edu":1,"astateredwolves.com":1,"astate.edu":1,"arkansastechsports.com":2,"atu.edu":2,"arkansasrazorbacks.com":1,"uark.edu":1,"uafortsmithlions.com":2,"uafs.edu":2,"ualr.edu":1,"uamsports.com":2,"uamont.edu":2,"uapblionsroar.com":1,"uapb.edu":1,"asburyeagles.com":3,"asbury.edu":3,"goashlandeagles.com":2,"ashland.edu":2,"assumptiongreyhounds.com":2,"assumption.edu":2,"auburntigers.com":1,"auburn.edu":1,"aumathletics.com":2,"aum.edu":2,"athletics.augsburg.edu":3,"augsburg.edu":3,"augustajags.com":2,"augusta.edu":2,"athletics.augustana.edu":3,"augustana.edu":3,"goaugie.com":2,"augie.edu":2,"athletics.aurora.edu":3,"aurora.edu":3,"acroos.com":3,"austincollege.edu":3,"letsgopeay.com":1,"apsu.edu":1,"averettcougars.com":3,"averett.edu":3,"athletics.apu.edu":2,"apu.edu":2,"babsonathletics.com":3,"babson.edu":3,"bwyellowjackets.com":3,"bw.edu":3,"ballstatesports.com":1,"bsu.edu":1,"bardathletics.com":3,"bard.edu":3,"gobarrybucs.com":2,"barry.edu":2,"bartonbulldogs.com":2,"barton.edu":2,"baruchathletics.com":3,"baruch.cuny.edu":3,"gobatesbobcats.com":3,"bates.edu":3,"vwuathletics.com":3,"vwu.edu":3,"baylorbears.com":1,"baylor.edu":1,"blazers.belhaven.edu":3,"belhaven.edu":3,"athletics.bellarmine.edu":1,"bellarmine.edu":1,"abbeyathletics.com":2,"bac.edu":2,"belmontbruins.com":1,"belmont.edu":1,"beloit.edu":3,"bsubeavers.com":2,"bemidjistate.edu":2,"benedicttigers.com":2,"benedict.edu":2,"benueagles.com":3,"ben.edu":3,"bentley.edu":2,"bereaathletics.com":3,"berea.edu":3,"berryvikings.com":3,"berry.edu":3,"bethanybison.com":3,"bethanywv.edu":3,"blcvikings.com":3,"blc.edu":3,"athletics.bethel.edu":3,"bethel.edu":3,"bcuathletics.com":1,"cookman.edu":1,"bubearcats.com":1,"binghamton.edu":1,"athletics.biola.edu":2,"biola.edu":2,"bhsuathletics.com":2,"bhsu.edu":2,"blackburnbeavers.com":3,"blackburn.edu":3,"bloomsburgathletics.com":2,"commonwealthu.edu":2,"gobstate.com":2,"bluefieldstate.edu":2,"blufftonbeavers.com":3,"bluffton.edu":3,"broncosports.com":1,"boisestate.edu":1,"bceagles.com":1,"bc.edu":1,"goterriers.com":1,"bu.edu":1,"bowdoin.edu":3,"bsubulldogs.com":2,"bowiestate.edu":2,"bgsufalcons.com":1,"bgsu.edu":1,"bradleybraves.com":1,"bradley.edu":1,"brandeisjudges.com":3,"brandeis.edu":3,"bctornados.com":3,"brevard.edu":3,"ubknights.com":2,"bridgeport.edu":2,"bridgewatereagles.com":3,"bridgewater.edu":3,"bsubears.com":3,"bridgew.edu":3,"byucougars.com":1,"byu.edu":1,"gobrockport.com":3,"brockport.edu":3,"brooklyncollegeathletics.com":3,"brooklyn.cuny.edu":3,"brownbears.com":1,"brown.edu":1,"bryantbulldogs.com":1,"bryant.edu":1,"brynmawr.edu":3,"bucknellbison.com":1,"bucknell.edu":1,"bvuathletics.com":3,"bvu.edu":3,"buffalostateathletics.com":3,"buffalostate.edu":3,"ubbulls.com":1,"buffalo.edu":1,"butlersports.com":1,"butler.edu":1,"cairnhighlanders.com":3,"cairn.edu":3,"broncoathletics.com":2,"cpp.edu":2,"caldwellathletics.com":2,"caldwell.edu":2,"cbulancers.com":1,"calbaptist.edu":1,"clusports.com":3,"callutheran.edu":3,"gopoly.com":1,"calpoly.edu":1,"otterathletics.com":2,"csumb.edu":2,"gorunners.com":1,"csub.edu":1,"chicowildcats.com":2,"csuchico.edu":2,"gotoros.com":2,"csudh.edu":2,"eastbaypioneers.com":2,"csueastbay.edu":2,"gobulldogs.com":1,"fresnostate.edu":1,"fullertontitans.com":1,"fullerton.edu":1,"gomatadors.com":1,"csun.edu":1,"hornetsports.com":1,"csus.edu":1,"csusbathletics.com":2,"csusb.edu":2,"warriorathletics.com":2,"csustan.edu":2,"lagoldeneagles.com":2,"calstatela.edu":2,"humboldtathletics.com":2,"humboldt.edu":2,"csusmcougars.com":2,"csusm.edu":2,"calvulcans.com":2,"pennwest.edu":2,"ucmercedbobcats.com":2,"ucmerced.edu":2,"calbears.com":1,"berkeley.edu":1,"ucdavisaggies.com":1,"ucdavis.edu":1,"ucirvinesports.com":1,"uci.edu":1,"uclabruins.com":1,"ucla.edu":1,"gohighlanders.com":1,"ucr.edu":1,"ucsdtritons.com":1,"ucsd.edu":1,"ucsbgauchos.com":1,"ucsb.edu":1,"goslugs.com":3,"ucsc.edu":3,"gocaltech.com":3,"caltech.edu":3,"calvinknights.com":3,"calvin.edu":3,"cameronaggies.com":2,"cameron.edu":2,"gocamels.com":1,"campbell.edu":1,"gogriffs.com":1,"canisius.edu":1,"rooathletics.com":3,"canton.edu":3,"capital.edu":3,"apps.carleton.edu":3,"carleton.edu":3,"athletics.carlow.edu":3,"carlow.edu":3,"athletics.cmu.edu":3,"cmu.edu":3,"gopios.com":3,"carrollu.edu":3,"cneagles.com":2,"cn.edu":2,"athletics.carthage.edu":3,"carthage.edu":3,"athletics.case.edu":3,"case.edu":3,"catawbaathletics.com":2,"catawba.edu":2,"catholicathletics.com":3,"catholic.edu":3,"cedarcrestathletics.com":3,"cedarcrest.edu":3,"yellowjackets.cedarville.edu":2,"cedarville.edu":2,"gocentenary.com":3,"centenary.edu":3,"centenarycyclones.com":3,"centenaryuniversity.edu":3,"ucasports.com":1,"uca.edu":1,"central.edu":3,"ccsubluedevils.com":1,"ccsu.edu":1,"ucfknights.com":1,"ucf.edu":1,"cmuchippewas.com":1,"cmich.edu":1,"ucmathletics.com":2,"ucmo.edu":2,"bronchosports.com":2,"uco.edu":2,"maraudersports.com":2,"centralstate.edu":2,"wildcatsports.com":2,"cwu.edu":2,"centrecolonels.com":3,"centre.edu":3,"chadroneagles.com":2,"csc.edu":2,"goswords.com":2,"chaminade.edu":2,"chapmanathletics.com":3,"chapman.edu":3,"cofcsports.com":1,"cofc.edu":1,"ucgoldeneagles.com":2,"ucwv.edu":2,"csusports.com":1,"charlestonsouthern.edu":1,"gochathamcougars.com":3,"chatham.edu":3,"griffinathletics.com":2,"chc.edu":2,"athletics.uchicago.edu":3,"uchicago.edu":3,"gocsucougars.com":1,"csu.edu":1,"gocuhawks.com":2,"chowan.edu":2,"cbubucs.com":2,"cbu.edu":2,"cnusports.com":3,"cnu.edu":3,"gobearcats.com":1,"uc.edu":1,"citadelsports.com":1,"citadel.edu":1,"ccnyathletics.com":3,"ccny.cuny.edu":3,"athletics.claflin.edu":2,"claflin.edu":2,"cmsathletics.org":3,"claremontmckenna.edu":3,"clariongoldeneagles.com":2,"clarkatlantasports.com":2,"cau.edu":2,"clarkathletics.com":3,"clarku.edu":3,"clarksonathletics.com":3,"clarkson.edu":3,"claytonstatesports.com":2,"clayton.edu":2,"clemsontigers.com":1,"clemson.edu":1,"csuvikings.com":1,"csuohio.edu":1,"goccusports.com":1,"coastal.edu":1,"fightingtigers.cobleskill.edu":3,"cobleskill.edu":3,"kohawkathletics.com":3,"coe.edu":3,"cokercobras.com":2,"coker.edu":2,"colby.edu":3,"colby-sawyerathletics.com":3,"colby-sawyer.edu":3,"gocolgateraiders.com":1,"colgate.edu":1,"cubuffs.com":1,"colorado.edu":1,"ccucougars.com":2,"ccu.edu":2,"cctigers.com":3,"coloradocollege.edu":3,"gomountainlions.com":2,"uccs.edu":2,"cmumavericks.com":2,"coloradomesa.edu":2,"minesathletics.com":2,"mines.edu":2,"gothunderwolves.com":2,"csupueblo.edu":2,"csurams.com":1,"colostate.edu":1,"gocolumbialions.com":1,"columbia.edu":1,"csucougars.com":2,"columbusstate.edu":2,"cumountainlions.com":2,"concord.edu":2,"gocobbers.com":3,"concordiacollege.edu":3,"cucougars.com":3,"cuchicago.edu":3,"cuigoldeneagles.com":2,"cui.edu":2,"athletics.concordia.edu":3,"concordia.edu":3,"cuwfalcons.com":3,"cuw.edu":3,"cspbears.com":2,"csp.edu":2,"uconnhuskies.com":1,"uconn.edu":1,"camelathletics.com":3,"conncoll.edu":3,"govalkyries.com":2,"converse.edu":2,"coppinstatesports.com":1,"coppin.edu":1,"cornellrams.com":3,"cornellcollege.edu":3,"cornellbigred.com":1,"cornell.edu":1,"cortland.edu":3,"athletics.covenant.edu":3,"covenant.edu":3,"gocreighton.com":1,"creighton.edu":1,"athletics.crown.edu":3,"crown.edu":3,"curryathletics.com":3,"curry.edu":3,"athletics.dyc.edu":2,"dyc.edu":2,"daemenwildcats.com":2,"daemen.edu":2,"udallasathletics.com":3,"udallas.edu":3,"dbupatriots.com":2,"dbu.edu":2,"dartmouthsports.com":1,"dartmouth.edu":1,"dupanthers.com":2,"davenport.edu":2,"davidsonwildcats.com":1,"davidson.edu":1,"senatornation.com":2,"dewv.edu":2,"daytonflyers.com":1,"udayton.edu":1,"deanbulldogs.com":3,"dean.edu":3,"bluehens.com":1,"udel.edu":1,"dsuhornets.com":1,"desu.edu":1,"delval.edu":3,"delhibroncos.com":3,"delhi.edu":3,"gostatesmen.com":2,"deltastate.edu":2,"denisonbigred.com":3,"denison.edu":3,"denverpioneers.com":1,"du.edu":1,"depaulbluedemons.com":1,"depaul.edu":1,"depauwtigers.com":3,"depauw.edu":3,"athletics.desales.edu":3,"desales.edu":3,"detroittitans.com":1,"udmercy.edu":1,"dickinsonathletics.com":3,"dickinson.edu":3,"udcfirebirds.com":2,"udc.edu":2,"dominicanathletics.com":2,"dominican.edu":2,"dustars.com":3,"dom.edu":3,"chargerathletics.com":2,"duny.edu":2,"godrakebulldogs.com":1,"drake.edu":1,"drewrangers.com":3,"drew.edu":3,"drexeldragons.com":1,"drexel.edu":1,"drurypanthers.com":2,"drury.edu":2,"dbq.edu":3,"goduke.com":1,"duke.edu":1,"goduquesne.com":1,"duq.edu":1,"goearlham.com":3,"earlham.edu":3,"ecupirates.com":1,"ecu.edu":1,"ecutigers.com":2,"ecok.edu":2,"esuwarriors.com":2,"esu.edu":2,"etsubucs.com":1,"etsu.edu":1,"lionathletics.com":1,"etamu.edu":1,"goetbutigers.com":3,"etbu.edu":3,"gowarriorathletics.com":3,"easternct.edu":3,"eiupanthers.com":1,"eiu.edu":1,"ekusports.com":1,"eku.edu":1,"emuroyals.com":3,"emu.edu":3,"emueagles.com":1,"emich.edu":1,"goeasternathletics.com":2,"enmu.edu":2,"goeasterneagles.com":3,"eastern.edu":3,"goeags.com":1,"ewu.edu":1,"eckerdtritons.com":2,"eckerd.edu":2,"edgewoodeagles.com":3,"edgewood.edu":3,"gofightingscots.com":2,"edinboro.edu":2,"ewutigerpride.com":2,"ecsuvikings.com":2,"ecsu.edu":2,"etownbluejays.com":3,"etown.edu":3,"elmhurstbluejays.com":3,"public.elmhurst.edu":3,"athletics.elmira.edu":3,"elmira.edu":3,"ecblazers.com":3,"elms.edu":3,"elonphoenix.com":1,"elon.edu":1,"erauathletics.com":2,"erau.edu":2,"emersonlions.com":3,"emerson.edu":3,"goeclions.com":2,"ec.edu":2,"goecsaints.com":3,"emmanuel.edu":3,"gowasps.com":2,"emoryhenry.edu":2,"emoryathletics.com":3,"emory.edu":3,"esuhornets.com":2,"emporia.edu":2,"ecgulls.com":3,"endicott.edu":3,"erskinesports.com":2,"erskine.edu":2,"eurekareddevils.com":3,"eureka.edu":3,"gopurpleaces.com":1,"evansville.edu":1,"fairfieldstags.com":1,"fairfield.edu":1,"fdudevils.com":3,"fdu.edu":3,"fduknights.com":1,"fightingfalcons.com":2,"fairmontstate.edu":2,"farmingdalesports.com":3,"farmingdale.edu":3,"fsubroncos.com":2,"uncfsu.edu":2,"felicianuathletics.com":2,"felician.edu":2,"ferrisstatebulldogs.com":2,"ferris.edu":2,"ferrumpanthers.com":3,"ferrum.edu":3,"findlayoilers.com":2,"findlay.edu":2,"fitchburgfalcons.com":3,"fitchburgstate.edu":3,"flaglerathletics.com":2,"flagler.edu":2,"floridagators.com":1,"ufl.edu":1,"famuathletics.com":1,"famu.edu":1,"fausports.com":1,"fau.edu":1,"fgcuathletics.com":1,"fgcu.edu":1,"floridatechsports.com":2,"fit.edu":2,"fiusports.com":1,"fiu.edu":1,"fscmocs.com":2,"flsouthern.edu":2,"seminoles.com":1,"fsu.edu":1,"fordhamsports.com":1,"fordham.edu":1,"fhsuathletics.com":2,"fhsu.edu":2,"goskyhawks.com":2,"fortlewis.edu":2,"fvsusports.com":2,"fvsu.edu":2,"fsurams.com":3,"framingham.edu":3,"fmupatriots.com":2,"fmarion.edu":2,"franciscanathletics.com":3,"franciscan.edu":3,"godiplomats.com":3,"fandm.edu":3,"franklingrizzlies.com":3,"franklincollege.edu":3,"fpuravens.com":2,"franklinpierce.edu":2,"fredoniabluedevils.com":3,"fredonia.edu":3,"fpuathletics.com":2,"fresno.edu":2,"frostburgsports.com":2,"frostburg.edu":2,"furmanpaladins.com":1,"furman.edu":1,"gallaudetbison.com":3,"gallaudet.edu":3,"gannonsports.com":2,"gannon.edu":2,"gwusports.com":1,"gardner-webb.edu":1,"geneseoknights.com":3,"geneseo.edu":3,"athletics.geneva.edu":3,"geneva.edu":3,"gfubruins.com":3,"georgefox.edu":3,"gomason.com":1,"gmu.edu":1,"gwsports.com":1,"gwu.edu":1,"guhoyas.com":1,"georgetown.edu":1,"georgiadogs.com":1,"uga.edu":1,"gcsubobcats.com":2,"gcsu.edu":2,"ramblinwreck.com":1,"gatech.edu":1,"gseagles.com":1,"georgiasouthern.edu":1,"gswcanes.com":2,"gsw.edu":2,"georgiastatesports.com":1,"gsu.edu":1,"gculions.com":2,"georgian.edu":2,"gettysburgsports.com":3,"gettysburg.edu":3,"gscpioneers.com":2,"glenville.edu":2,"gbcathletics.com":2,"gbc.edu":2,"gozags.com":1,"gonzaga.edu":1,"athletics.gordon.edu":3,"gordon.edu":3,"athletics.goucher.edu":3,"goucher.edu":3,"gsutigers.com":1,"gram.edu":1,"gculopes.com":1,"gcu.edu":1,"gvsulakers.com":2,"gvsu.edu":2,"greensborocollegesports.com":3,"greensboro.edu":3,"greenville.edu":3,"pioneers.grinnell.edu":3,"grinnell.edu":3,"athletics.gcc.edu":3,"gcc.edu":3,"guilford.edu":3,"gustavus.edu":3,"gwyneddathletics.com":3,"gmercyu.edu":3,"hamilton.edu":3,"hamlineathletics.com":3,"hamline.edu":3,"hscathletics.com":3,"hsc.edu":3,"hamptonpirates.com":1,"hamptonu.edu":1,"athletics.hanover.edu":3,"hanover.edu":3,"hsuathletics.com":3,"hsutx.edu":3,"hardingsports.com":2,"harding.edu":2,"hartfordhawks.com":3,"hartford.edu":3,"hartwickhawks.com":3,"hartwick.edu":3,"gocrimson.com":1,"harvard.edu":1,"haverfordathletics.com":3,"haverford.edu":3,"hawaiiathletics.com":1,"manoa.hawaii.edu":1,"hiloathletics.com":2,"uhh.hawaii.edu":2,"hpusharks.com":2,"hpu.edu":2,"bergathletics.com":3,"heidelberg.edu":3,"hsusports.com":2,"hsu.edu":2,"hendrixwarriors.com":3,"hendrix.edu":3,"highpointpanthers.com":1,"highpoint.edu":1,"hilberthawks.com":3,"hilbert.edu":3,"hillsdalechargers.com":2,"hillsdale.edu":2,"hiramterriers.com":3,"hiram.edu":3,"hwsathletics.com":3,"hws.edu":3,"gohofstra.com":1,"hofstra.edu":1,"hollinssports.com":3,"hollins.edu":3,"goholycross.com":1,"holycross.edu":1,"athletics.holyfamily.edu":2,"holyfamily.edu":2,"hoodathletics.com":3,"hood.edu":3,"athletics.hope.edu":3,"hope.edu":3,"athletics.houghton.edu":3,"houghton.edu":3,"uhcougars.com":1,"uh.edu":1,"hcuhuskies.com":1,"hc.edu":1,"hpusports.com":3,"hputx.edu":3,"hubison.com":1,"howard.edu":1,"huntercollegeathletics.com":3,"hunter.cuny.edu":3,"huntingdonhawks.com":3,"huntingdon.edu":3,"hussoneagles.com":3,"husson.edu":3,"govandals.com":1,"uidaho.edu":1,"isubengals.com":1,"isu.edu":1,"illinoiscollegeathletics.com":3,"ic.edu":3,"illinoistechathletics.com":3,"iit.edu":3,"goredbirds.com":1,"illinoisstate.edu":1,"iwusports.com":3,"iwu.edu":3,"uicflames.com":1,"uic.edu":1,"uisprairiestars.com":2,"uis.edu":2,"fightingillini.com":1,"illinois.edu":1,"gomightymacs.com":3,"immaculata.edu":3,"uiwcardinals.com":1,"uiw.edu":1,"iuindyjags.com":1,"indianapolis.iu.edu":1,"gosycamores.com":1,"indstate.edu":1,"iupathletics.com":2,"iup.edu":2,"iuhoosiers.com":1,"iub.edu":1,"uindyathletics.com":2,"uindy.edu":2,"ionagaels.com":1,"iona.edu":1,"hawkeyesports.com":1,"uiowa.edu":1,"cyclones.com":1,"iastate.edu":1,"athletics.ithaca.edu":3,"ithaca.edu":3,"gojsutigers.com":1,"jsums.edu":1,"jaxstatesports.com":1,"jsu.edu":1,"judolphins.com":1,"ju.edu":1,"jmusports.com":1,"jmu.edu":1,"jimmiepride.com":2,"uj.edu":2,"jessupathletics.com":2,"jessup.edu":2,"jcusports.com":3,"jcu.edu":3,"johnjayathletics.com":3,"jjay.cuny.edu":3,"hopkinssports.com":3,"jhu.edu":3,"providence.jwuathletics.com":3,"jwu.edu":3,"charlotte.jwuathletics.com":3,"goldenbullsports.com":2,"jcsu.edu":2,"juniatasports.net":3,"juniata.edu":3,"hornets.kzoo.edu":3,"kzoo.edu":3,"kuathletics.com":1,"ku.edu":1,"kstatesports.com":1,"k-state.edu":1,"keanathletics.com":3,"kean.edu":3,"keeneowls.com":3,"keene.edu":3,"ksuowls.com":1,"kennesaw.edu":1,"kentstatesports.com":1,"kent.edu":1,"ukathletics.com":1,"uky.edu":1,"ksuthorobreds.com":2,"kysu.edu":2,"kwcpanthers.com":2,"kwc.edu":2,"athletics.kenyon.edu":3,"kenyon.edu":3,"keukaathletics.com":3,"keuka.edu":3,"gokcgiants.com":3,"keystone.edu":3,"kingtornado.com":2,"king.edu":2,"kings.edu":3,"prairiefire.knox.edu":3,"knox.edu":3,"kubears.com":2,"kutztown.edu":2,"larochesports.com":3,"laroche.edu":3,"goexplorers.com":1,"lasalle.edu":1,"leopardathletics.com":3,"laverne.edu":3,"goleopards.com":1,"lafayette.edu":1,"lagrangepanthers.com":3,"lagrange.edu":3,"lakeeriestorm.com":2,"lec.edu":2,"goforesters.com":3,"lakeforest.edu":3,"lssulakers.com":2,"lssu.edu":2,"lakelandmuskies.com":3,"lakeland.edu":3,"lamarcardinals.com":1,"lamar.edu":1,"lbcchargers.com":3,"lbc.edu":3,"landerbearcats.com":2,"lander.edu":2,"golcdragons.com":2,"lanecollege.edu":2,"laserpride.lasell.edu":3,"lasell.edu":3,"vikings.lawrence.edu":3,"lawrence.edu":3,"lemoynedolphins.com":1,"lemoyne.edu":1,"godutchmen.com":3,"lvc.edu":3,"leeuflames.com":2,"leeuniversity.edu":2,"lmcbobcats.com":2,"lmc.edu":2,"lehighsports.com":1,"lehigh.edu":1,"lehmanathletics.com":3,"lehman.edu":3,"athletics.loc.edu":2,"loc.edu":2,"lrbears.com":2,"lr.edu":2,"lesleyathletics.com":3,"lesley.edu":3,"letuathletics.com":3,"letu.edu":3,"golcathletics.com":3,"lclark.edu":3,"lewisflyers.com":2,"lewisu.edu":2,"libertyflames.com":1,"liberty.edu":1,"lmurailsplitters.com":2,"lmunet.edu":2,"lubluetigers.com":2,"lincolnu.edu":2,"lulions.com":2,"lincoln.edu":2,"lindenwoodlions.com":1,"lindenwood.edu":1,"golinfieldwildcats.com":3,"linfield.edu":3,"lipscombsports.com":1,"lipscomb.edu":1,"bluebearathletics.com":2,"livingstone.edu":2,"lockhavenathletics.com":2,"lockhaven.edu":2,"longbeachstate.com":1,"csulb.edu":1,"liuathletics.com":1,"liu.edu":1,"longwoodlancers.com":1,"longwood.edu":1,"duhawks.com":3,"loras.edu":3,"lsusports.net":1,"lsu.edu":1,"latechsports.com":1,"latech.edu":1,"ragincajuns.com":1,"louisiana.edu":1,"ulmwarhawks.com":1,"ulm.edu":1,"gocards.com":1,"louisville.edu":1,"lmulions.com":1,"lmu.edu":1,"loyolaramblers.com":1,"luc.edu":1,"loyolagreyhounds.com":1,"loyola.edu":1,"lcuchaps.com":2,"lcu.edu":2,"sports.luther.edu":3,"luther.edu":3,"lycomingathletics.com":3,"lycoming.edu":3,"lynchburgsports.com":3,"lynchburg.edu":3,"lynnfightingknights.com":2,"lynn.edu":2,"lyonscots.com":3,"lyon.edu":3,"macalester.edu":3,"marinersports.org":3,"mainemaritime.edu":3,"goblackbears.com":1,"umaine.edu":1,"goumfbeavers.com":3,"umf.maine.edu":3,"owls.umpi.edu":3,"umpi.edu":3,"malonepioneers.com":2,"malone.edu":2,"muspartans.com":3,"manchester.edu":3,"gojaspers.com":1,"manhattan.edu":1,"govaliants.com":3,"mville.edu":3,"gomounties.com":2,"mbusabercats.com":3,"mbu.edu":3,"sabreathletics.com":3,"marianuniversity.edu":3,"pioneers.marietta.edu":3,"marietta.edu":3,"goredfoxes.com":1,"marist.edu":1,"maritimeathletics.com":3,"sunymaritime.edu":3,"gomarquette.com":1,"marquette.edu":1,"marshilllions.com":2,"mhu.edu":2,"herdzone.com":1,"marshall.edu":1,"mlcknights.com":3,"mlc-wels.edu":3,"goumary.com":2,"umary.edu":2,"marybaldwinathletics.com":3,"marybaldwin.edu":3,"umhb.edu":3,"umweagles.com":3,"umw.edu":3,"umeshawksports.com":1,"wwwcp.umes.edu":1,"umbcretrievers.com":1,"umbc.edu":1,"umterps.com":1,"umd.edu":1,"marymountsaints.com":3,"marymount.edu":3,"mcscots.com":3,"maryvillecollege.edu":3,"maryvillesaints.com":2,"maryville.edu":2,"marywoodpacers.com":3,"marywood.edu":3,"athletics.mcla.edu":3,"mcla.edu":3,"mitathletics.com":3,"web.mit.edu":3,"mmabucs.com":3,"maritime.edu":3,"umassathletics.com":1,"umass.edu":1,"beaconsathletics.com":3,"umb.edu":3,"corsairathletics.com":3,"umassd.edu":3,"goriverhawks.com":1,"uml.edu":1,"mcdaniel.edu":3,"mckbearcats.com":2,"mckendree.edu":2,"mcmurrysports.com":3,"mcm.edu":3,"mcneesesports.com":1,"mcneese.edu":1,"mecathletics.com":3,"mec.cuny.edu":3,"gotigersgo.com":1,"memphis.edu":1,"menloathletics.com":2,"menlo.edu":2,"mercerbears.com":1,"www2.mercer.edu":1,"mercyathletics.com":2,"mercy.edu":2,"hurstathletics.com":2,"mercyhurst.edu":2,"goavengingangels.com":3,"meredith.edu":3,"merrimackathletics.com":1,"merrimack.edu":1,"gomessiah.com":3,"messiah.edu":3,"mumonarchs.com":3,"methodist.edu":3,"roadrunnersathletics.com":2,"msudenver.edu":2,"miamihurricanes.com":1,"miami.edu":1,"miamiredhawks.com":1,"miamioh.edu":1,"mgoblue.com":1,"umich.edu":1,"msuspartans.com":1,"msu.edu":1,"michigantechhuskies.com":2,"mtu.edu":2,"mgaknights.com":2,"mga.edu":2,"goblueraiders.com":1,"mtsu.edu":1,"middlebury.edu":3,"msumustangs.com":2,"msutexas.edu":2,"milesgoldenbears.com":2,"miles.edu":2,"millersvilleathletics.com":2,"millersville.edu":2,"athletics.millikin.edu":3,"millikin.edu":3,"gomajors.com":3,"millsaps.edu":3,"go-raiders.com":3,"msoe.edu":3,"msumavericks.com":2,"mnsu.edu":2,"msumdragons.com":2,"mnstate.edu":2,"goldeneaglesports.com":2,"umcrookston.edu":2,"umdbulldogs.com":2,"d.umn.edu":2,"gophersports.com":1,"umn.edu":1,"morriscougars.com":3,"morris.umn.edu":3,"msubeavers.com":2,"minotstateu.edu":2,"misericordia.edu":3,"olemisssports.com":1,"olemiss.edu":1,"gochoctaws.com":2,"mc.edu":2,"hailstate.com":1,"msstate.edu":1,"owlsathletics.com":3,"muw.edu":3,"mvsusports.com":1,"mvsu.edu":1,"minerathletics.com":2,"mst.edu":2,"mssulions.com":2,"mssu.edu":2,"missouristatebears.com":1,"missouristate.edu":1,"gogriffons.com":2,"missouriwestern.edu":2,"mutigers.com":1,"missouri.edu":1,"kcroos.com":1,"umkc.edu":1,"umsltritons.com":2,"umsl.edu":2,"mitchellathletics.com":3,"mitchell.edu":3,"molloylions.com":2,"molloy.edu":2,"monmouthscots.com":3,"monmouthcollege.edu":3,"monmouthhawks.com":1,"monmouth.edu":1,"gogriz.com":1,"umt.edu":1,"msubsports.com":2,"msubillings.edu":2,"msubobcats.com":1,"montana.edu":1,"montclairathletics.com":3,"montclair.edu":3,"montevallofalcons.com":2,"montevallo.edu":2,"moraviansports.com":3,"moravian.edu":3,"msueagles.com":1,"moreheadstate.edu":1,"morehouseathletics.com":2,"morehouse.edu":2,"morganstatebears.com":1,"morgan.edu":1,"morrisvillemustangs.com":3,"morrisville.edu":3,"mountieathletics.com":3,"mtaloy.edu":3,"mtholyoke.edu":3,"umotrojans.com":2,"umo.edu":2,"msjlions.com":3,"msj.edu":3,"umsvathletics.com":3,"mountsaintvincent.edu":3,"msmcknights.com":3,"msmc.edu":3,"mountathletics.com":1,"msmary.edu":1,"athletics.mountunion.edu":3,"mountunion.edu":3,"muhlenbergsports.com":3,"muhlenberg.edu":3,"goracers.com":1,"murraystate.edu":1,"fightingmuskies.com":3,"muskingum.edu":3,"nazathletics.com":3,"naz.edu":3,"omavs.com":1,"unomaha.edu":1,"nwusports.com":3,"nebrwesleyan.edu":3,"lopers.com":2,"unk.edu":2,"huskers.com":1,"unl.edu":1,"neumannathletics.com":3,"neumann.edu":3,"unlvrebels.com":1,"unlv.edu":1,"nevadawolfpack.com":1,"unr.edu":1,"athletics.une.edu":3,"une.edu":3,"athletics.nec.edu":3,"nec.edu":3,"unhwildcats.com":1,"unh.edu":1,"newhavenchargers.com":2,"newhaven.edu":2,"njithighlanders.com":1,"njit.edu":1,"tcnjathletics.com":3,"tcnj.edu":3,"golobos.com":1,"unm.edu":1,"nmhuathletics.com":2,"nmhu.edu":2,"nmstatesports.com":1,"nmsu.edu":1,"unoprivateers.com":1,"uno.edu":1,"nphawks.com":3,"newpaltz.edu":3,"gonyuathletics.com":3,"nyu.edu":3,"newberrywolves.com":2,"newberry.edu":2,"newmanjets.com":2,"newmanu.edu":2,"purpleeagles.com":1,"niagara.edu":1,"geauxcolonels.com":1,"nicholls.edu":1,"nicholsathletics.com":3,"nichols.edu":3,"nsuspartans.com":1,"nsu.edu":1,"roarlions.com":1,"una.edu":1,"uncabulldogs.com":1,"unca.edu":1,"ncataggies.com":1,"ncat.edu":1,"nccueaglepride.com":1,"nccu.edu":1,"gopack.com":1,"ncsu.edu":1,"ncwsports.com":3,"ncwu.edu":3,"uncwsports.com":1,"uncw.edu":1,"goheels.com":1,"unc.edu":1,"charlotte49ers.com":1,"charlotte.edu":1,"uncgspartans.com":1,"uncg.edu":1,"uncpbraves.com":2,"uncp.edu":2,"northcentralcardinals.com":3,"noctrl.edu":3,"ncurams.com":3,"northcentral.edu":3,"fightinghawks.com":1,"und.edu":1,"gobison.com":1,"ndsu.edu":1,"unfospreys.com":1,"unf.edu":1,"ungathletics.com":2,"ung.edu":2,"nguathletics.com":2,"ngu.edu":2,"northpark.edu":3,"meangreensports.com":1,"unt.edu":1,"goriverhawksgo.com":2,"nsuok.edu":2,"nuhuskies.com":1,"northeastern.edu":1,"nauathletics.com":1,"nau.edu":1,"uncbears.com":1,"unco.edu":1,"niuhuskies.com":1,"niu.edu":1,"unipanthers.com":1,"uni.edu":1,"nkunorse.com":1,"nku.edu":1,"nmuwildcats.com":2,"nmu.edu":2,"nsuwolves.com":2,"northern.edu":2,"bearcatsports.com":2,"nwmissouri.edu":2,"nnusports.com":2,"nnu.edu":2,"riderangersride.com":2,"nwosu.edu":2,"nsudemons.com":1,"nsula.edu":1,"nusports.com":1,"northwestern.edu":1,"unweagles.com":3,"unwsp.edu":3,"gonorthwood.com":2,"northwood.edu":2,"norwichathletics.com":3,"norwich.edu":3,"fightingirish.com":1,"nd.edu":1,"notredamegators.com":3,"ndm.edu":3,"nsusharks.com":2,"nova.edu":2,"goldengrizzlies.com":1,"oakland.edu":1,"goyeo.com":3,"oberlin.edu":3,"oxyathletics.com":3,"oxy.edu":3,"gopetrels.com":3,"oglethorpe.edu":3,"ohiodominicanpanthers.com":2,"ohiodominican.edu":2,"onusports.com":3,"onu.edu":3,"ohiostatebuckeyes.com":1,"osu.edu":1,"ohiobobcats.com":1,"ohio.edu":1,"battlingbishops.com":3,"owu.edu":3,"soonersports.com":1,"ou.edu":1,"obubison.com":2,"okbu.edu":2,"oceagles.com":2,"oc.edu":2,"okstate.com":1,"okstate.edu":1,"odusports.com":1,"odu.edu":1,"olivetcomets.com":3,"uolivet.edu":3,"oneontaathletics.com":3,"suny.oneonta.edu":3,"oruathletics.com":1,"oru.edu":1,"goducks.com":1,"uoregon.edu":1,"osubeavers.com":1,"oregonstate.edu":1,"oswegolakers.com":3,"oswego.edu":3,"otterbeincardinals.com":3,"otterbein.edu":3,"obutigers.com":2,"obu.edu":2,"uofoathletics.com":3,"ozarks.edu":3,"paceuathletics.com":2,"pace.edu":2,"pacifictigers.com":1,"pacific.edu":1,"golutes.com":3,"plu.edu":3,"goboxers.com":3,"pacificu.edu":3,"pbasailfish.com":2,"pba.edu":2,"athletics.pct.edu":3,"pct.edu":3,"psaltoonalions.com":3,"altoona.psu.edu":3,"psblions.com":3,"pserie.psu.edu":3,"athletics.hbg.psu.edu":3,"hbg.psu.edu":3,"psuberksathletics.com":3,"berks.psu.edu":3,"pennathletics.com":1,"upenn.edu":1,"abingtonsports.com":3,"abington.psu.edu":3,"psubrandywineathletics.com":3,"brandywine.psu.edu":3,"gopsusports.com":1,"psu.edu":1,"pepperdinewaves.com":1,"pepperdine.edu":1,"gofalconsports.com":3,"pfeiffer.edu":3,"piedmontlions.com":3,"piedmont.edu":3,"pittstategorillas.com":2,"pittstate.edu":2,"pittsburghpanthers.com":1,"pitt.edu":1,"athletics.pittbradford.org":3,"upb.pitt.edu":3,"pittgreensburgathletics.com":3,"greensburg.pitt.edu":3,"pittjohnstownathletics.com":2,"upj.pitt.edu":2,"gocardinalsports.com":3,"plattsburgh.edu":3,"athletics.plymouth.edu":3,"plymouth.edu":3,"plnusealions.com":2,"pointloma.edu":2,"pointparksports.com":2,"pointpark.edu":2,"wildcats.sunypoly.edu":3,"sunypoly.edu":3,"sagehens.com":3,"pomona.edu; www.pitzer.edu":3,"portlandpilots.com":1,"up.edu":1,"goviks.com":1,"pdx.edu":1,"posteagles.com":2,"post.edu":2,"potsdambears.com":3,"potsdam.edu":3,"pvpanthers.com":1,"pvamu.edu":1,"goprattgo.com":3,"pratt.edu":3,"gobluehose.com":1,"presby.edu":1,"goprincetontigers.com":1,"princeton.edu":1,"principiaathletics.com":3,"principiacollege.edu":3,"friars.com":1,"providence.edu":1,"uprb.edu":2,"uprm.edu":2,"estudiantes.uprrp.edu":2,"uprrp.edu":2,"loggerathletics.com":3,"pugetsound.edu":3,"purchasecollegeathletics.com":3,"purchase.edu":3,"gomastodons.com":1,"pfw.edu":1,"purduesports.com":1,"purdue.edu":1,"pnwathletics.com":2,"pnw.edu":2,"queensknights.com":2,"qc.cuny.edu":2,"queensathletics.com":1,"queens.edu":1,"quhawks.com":2,"quincy.edu":2,"gobobcats.com":1,"quinnipiac.edu":1,"radfordathletics.com":1,"radford.edu":1,"ramapoathletics.com":3,"ramapo.edu":3,"randolphwildcats.com":3,"randolphcollege.edu":3,"rmcathletics.com":3,"rmc.edu":3,"goredlands.com":3,"redlands.edu":3,"regentroyals.com":3,"regent.edu":3,"goregispride.com":3,"regiscollege.edu":3,"regisrangers.com":2,"regis.edu":2,"rpiathletics.com":3,"rpi.edu":3,"gorhody.com":1,"uri.edu":1,"goanchormen.com":3,"ric.edu":3,"rhodeslynx.com":3,"rhodes.edu":3,"riceowls.com":1,"rice.edu":1,"richmondspiders.com":1,"richmond.edu":1,"gobroncs.com":1,"rider.edu":1,"riponredhawks.com":3,"ripon.edu":3,"rivierathletics.com":3,"rivier.edu":3,"maroons.roanoke.edu":3,"roanoke.edu":3,"rmucolonials.com":1,"rmu.edu":1,"robertsredhawks.com":2,"roberts.edu":2,"rochester.edu":3,"ritathletics.com":3,"rit.edu":3,"rockfordregents.com":3,"rockford.edu":3,"rockhursthawks.com":2,"rockhurst.edu":2,"rwuhawks.com":3,"rwu.edu":3,"rsuhillcats.com":2,"rsu.edu":2,"rollinssports.com":2,"rollins.edu":2,"rooseveltlakers.com":2,"roosevelt.edu":2,"rose-hulman.edu":3,"rowanathletics.com":3,"rowan.edu":3,"sagegators.com":3,"sage.edu":3,"scarletraptors.com":3,"camden.rutgers.edu":3,"rutgersnewarkathletics.com":3,"newark.rutgers.edu":3,"scarletknights.com":1,"rutgers.edu":1,"sacredheartpioneers.com":1,"sacredheart.edu":1,"svsucardinals.com":2,"svsu.edu":2,"gobennies.com":3,"csbsju.edu":3,"seueagles.com":3,"steu.edu":3,"sfuathletics.com":1,"francis.edu":1,"usjbluejays.com":3,"usj.edu":3,"gomonks.com":3,"sjcme.edu":3,"salem.edu":3,"salemstatevikings.com":3,"salemstate.edu":3,"salemtigers.com":2,"salemu.edu":2,"suseagulls.com":3,"salisbury.edu":3,"salveathletics.com":3,"salve.edu":3,"gobearkats.com":1,"shsu.edu":1,"samfordsports.com":1,"samford.edu":1,"usdtoreros.com":1,"sandiego.edu":1,"goaztecs.com":1,"sdsu.edu":1,"usfdons.com":1,"usfca.edu":1,"sfstategators.com":2,"sfsu.edu":2,"sjsuspartans.com":1,"sjsu.edu":1,"santaclarabroncos.com":1,"scu.edu":1,"gogryphons.com":3,"sarahlawrence.edu":3,"ssuathletics.com":2,"savannahstate.edu":2,"schreinermountaineers.com":3,"schreiner.edu":3,"athletics.scranton.edu":3,"scranton.edu":3,"spufalcons.com":2,"spu.edu":2,"goseattleu.com":1,"seattleu.edu":1,"shupirates.com":1,"shu.edu":1,"setonhill.edu":2,"sewaneetigers.com":3,"sewanee.edu":3,"shawbears.com":2,"shawuniversity.edu":2,"ssubears.com":2,"shawnee.edu":2,"suhornets.com":3,"su.edu":3,"shepherdrams.com":2,"shepherd.edu":2,"shipraiders.com":2,"ship.edu":2,"goshorterhawks.com":2,"shorter.edu":2,"sienasaints.com":1,"siena.edu":1,"athletics.simmons.edu":3,"simmons.edu":3,"athletics.sfu.ca":2,"sfu.ca":2,"simpsonathletics.com":3,"simpson.edu":3,"usfcougars.com":2,"usiouxfalls.edu":2,"skidmoreathletics.com":3,"skidmore.edu":3,"rockathletics.com":2,"sru.edu":2,"gosmithbears.com":3,"smith.edu":3,"sonomaseawolves.com":2,"sonoma.edu":2,"usajaguars.com":1,"southalabama.edu":1,"gamecocksonline.com":1,"sc.edu":1,"pacersports.com":2,"usca.edu":2,"uscbathletics.com":2,"uscb.edu":2,"scsuathletics.com":1,"scsu.edu":1,"upstatespartans.com":1,"uscupstate.edu":1,"goyotes.com":1,"usd.edu":1,"gorockers.com":2,"sdmines.sdsmt.edu":2,"gojacks.com":1,"sdstate.edu":1,"gousfbulls.com":1,"usf.edu":1,"semoredhawks.com":1,"semo.edu":1,"lionsports.net":1,"southeastern.edu":1,"gosoutheastern.com":2,"se.edu":2,"muleriderathletics.com":2,"saumag.edu":2,"usctrojans.com":1,"usc.edu":1,"scsuowls.com":2,"southernct.edu":2,"siusalukis.com":1,"siuc.edu":1,"siuecougars.com":1,"siue.edu":1,"usiscreamingeagles.com":1,"usi.edu":1,"southernmainehuskies.com":3,"usm.maine.edu":3,"smumustangs.com":1,"smu.edu":1,"southernmiss.com":1,"usm.edu":1,"snuathletics.com":2,"snu.edu":2,"snhupenmen.com":2,"snhu.edu":2,"gojagsports.com":1,"subr.edu":1,"suutbirds.com":1,"suu.edu":1,"knightathletics.com":3,"svu.edu":3,"swuathletics.com":2,"swu.edu":2,"sbubearcats.com":2,"sbuniv.edu":2,"smsumustangs.com":2,"smsu.edu":2,"swosuathletics.com":2,"swosu.edu":2,"southwesternpirates.com":3,"southwestern.edu":3,"spaldingathletics.com":3,"spalding.edu":3,"shcbadgers.com":2,"shc.edu":2,"springfield.edu":3,"springfieldcollege.edu":3,"saintanselmhawks.com":2,"anselm.edu":2,"gobonnies.com":1,"sbu.edu":1,"stkatesathletics.com":3,"stkate.edu":3,"stcloudstate.edu":2,"gohilltoppers.com":2,"stedwards.edu":2,"sjfathletics.com":3,"sjf.edu":3,"redstormsports.com":1,"stjohns.edu":1,"gojohnnies.com":3,"sjbkathletics.com":3,"sjny.edu":3,"sjuhawks.com":1,"sju.edu":1,"sjliathletics.com":3,"saintsathletics.com":3,"stlawu.edu":3,"saintleolions.com":2,"saintleo.edu":2,"slubillikens.com":1,"slu.edu":1,"smusaints.com":2,"stmartin.edu":2,"saintmaryssports.com":3,"smumn.edu":3,"rattlerathletics.com":2,"stmarytx.edu":2,"smcgaels.com":1,"stmarys-ca.edu":1,"belles.saintmarys.edu":3,"saintmarys.edu":3,"smcmathletics.com":3,"smcm.edu":3,"smcathletics.com":2,"smcvt.edu":2,"athletics.snc.edu":3,"snc.edu":3,"athletics.stolaf.edu":3,"stolaf.edu":3,"saintpeterspeacocks.com":1,"saintpeters.edu.":1,"csssaints.com":3,"css.edu":3,"ustcelts.com":3,"stthom.edu":3,"stacathletics.com":2,"stac.edu":2,"tommiesports.com":1,"stthomas.edu":1,"athletics.stvincent.edu":3,"stvincent.edu":3,"gostanford.com":1,"stanford.edu":1,"csidolphins.com":2,"csi.cuny.edu":2,"sfajacks.com":1,"sfasu.edu":1,"gohatters.com":1,"stetson.edu":1,"stevensducks.com":3,"stevens.edu":3,"gomustangsports.com":3,"stevenson.edu":3,"stocktonathletics.com":3,"stockton.edu":3,"stonehillskyhawks.com":1,"stonehill.edu":1,"stonybrookathletics.com":1,"stonybrook.edu":1,"gosuffolkrams.com":3,"suffolk.edu":3,"srlobos.com":2,"sulross.edu":2,"oldwestburypanthers.com":3,"oldwestbury.edu":3,"gosusqu.com":3,"susqu.edu":3,"swarthmoreathletics.com":3,"swarthmore.edu":3,"vixenathletics.com":3,"sbc.edu":3,"cuse.com":1,"syracuse.edu":1,"tampaspartans.com":2,"ut.edu":2,"tarletonsports.com":1,"tarleton.edu":1,"owlsports.com":1,"temple.edu":1,"tsutigers.com":1,"tnstate.edu":1,"ttusports.com":1,"tntech.edu":1,"gomocs.com":1,"utc.edu":1,"utsports.com":1,"utk.edu":1,"utmsports.com":1,"utm.edu":1,"12thman.com":1,"tamu.edu":1,"godustdevils.com":2,"tamiu.edu":2,"goislanders.com":1,"tamucc.edu":1,"javelinaathletics.com":2,"tamuk.edu":2,"utamavs.com":1,"uta.edu":1,"gofrogs.com":1,"tcu.edu":1,"tlubulldogs.com":3,"tlu.edu":3,"goutrgv.com":1,"utrgv.edu":1,"tsusports.com":1,"tsu.edu":1,"txstatebobcats.com":1,"txstate.edu":1,"texastech.com":1,"ttu.edu":1,"twuathletics.com":2,"twu.edu":2,"texaslonghorns.com":1,"utexas.edu":1,"utepminers.com":1,"utep.edu":1,"goutsa.com":1,"utsa.edu":1,"uttylerpatriots.com":2,"uttyler.edu":2,"thielathletics.com":3,"thiel.edu":3,"thomasathletics.com":3,"thomas.edu":3,"jeffersonrams.com":2,"jefferson.edu":2,"thomasmoresaints.com":2,"thomasmore.edu":2,"gotiffindragons.com":2,"tiffin.edu":2,"utrockets.com":1,"utoledo.edu":1,"towsontigers.com":1,"towson.edu":1,"transysports.com":3,"transy.edu":3,"tnutrojans.com":2,"trevecca.edu":2,"trinethunder.com":3,"trine.edu":3,"bantamsports.com":3,"trincoll.edu":3,"trinitytigers.com":3,"trinity.edu":3,"troytrojans.com":1,"troy.edu":1,"trumanbulldogs.com":2,"truman.edu":2,"gotuftsjumbos.com":3,"tufts.edu":3,"tulanegreenwave.com":1,"tulane.edu":1,"tulsahurricane.com":1,"utulsa.edu":1,"tusculumpioneers.com":2,"tusculum.edu":2,"goldentigersports.com":2,"tuskegee.edu":2,"goairforcefalcons.com":1,"usafa.edu":1,"coastguardathletics.com":3,"uscga.edu":3,"usmmasports.com":3,"usmma.edu":3,"goarmywestpoint.com":1,"westpoint.edu":1,"navysports.com":1,"usna.edu":1,"unionathletics.com":3,"union.edu":3,"uuathletics.com":2,"uu.edu":2,"uiupeacocks.com":2,"uiu.edu":2,"ursinusathletics.com":3,"ursinus.edu":3,"ursulinearrows.com":2,"ursuline.edu":2,"utpbfalcons.com":2,"utpb.edu":2,"utdcomets.com":2,"utdallas.edu":2,"utahutes.com":1,"utah.edu":1,"utahstateaggies.com":1,"usu.edu":1,"utahtechtrailblazers.com":1,"utahtech.edu":1,"gouvu.com":1,"uvu.edu":1,"uticapioneers.com":3,"utica.edu":3,"vstateblazers.com":2,"valdosta.edu":2,"valpoathletics.com":1,"valpo.edu":1,"vucommodores.com":1,"vanderbilt.edu":1,"vanguardlions.com":2,"vanguard.edu":2,"vassarathletics.com":3,"vassar.edu":3,"uvmathletics.com":1,"uvm.edu":1,"castletonsports.com":3,"castleton.edu":3,"lyndonhornets.com":3,"vermontstate.edu":3,"nvubadgers.com":3,"villanova.com":1,"villanova.edu":1,"virginiasports.com":1,"virginia.edu":1,"uvawisecavs.com":2,"uvawise.edu":2,"vcuathletics.com":1,"vcu.edu":1,"vmikeydets.com":1,"vmi.edu":1,"hokiesports.com":1,"vt.edu":1,"govsutrojans.com":2,"vsu.edu":2,"vuusports.com":2,"vuu.edu":2,"sports.wabash.edu":3,"wabash.edu":3,"wagnerathletics.com":1,"wagner.edu":1,"godeacs.com":1,"wfu.edu":1,"athletics.walsh.edu":2,"walsh.edu":2,"warrenwilsonowls.com":3,"warren-wilson.edu":3,"go-knights.net":3,"wartburg.edu":3,"wusports.com":2,"washburn.edu":2,"gohuskies.com":1,"washington.edu":1,"generalssports.com":3,"wlu.edu":3,"gopresidents.com":3,"washjeff.edu":3,"washingtoncollegesports.com":3,"washcoll.edu":3,"wsucougars.com":1,"wsu.edu":1,"washubears.com":3,"washu.edu":3,"wsuathletics.com":2,"wayne.edu":2,"wscwildcats.com":2,"wsc.edu":2,"waynesburgsports.com":3,"waynesburg.edu":3,"weberstatesports.com":1,"weber.edu":1,"websterathletics.com":3,"webster.edu":3,"wellesleyblue.com":3,"wellesley.edu":3,"wentworthathletics.com":3,"wit.edu":3,"wesleyan.edu":3,"uwaathletics.com":2,"uwa.edu":2,"wcupagoldenrams.com":2,"wcupa.edu":2,"goargos.com":2,"uwf.edu":2,"uwgathletics.com":2,"westga.edu":2,"hilltoppersports.com":2,"westliberty.edu":2,"gobuffsgo.com":2,"wtamu.edu":2,"wvsuyellowjackets.com":2,"wvstateu.edu":2,"wvusports.com":1,"wvu.edu":1,"wesleyanbobcats.com":2,"wvwc.edu":2,"catamountsports.com":1,"wcu.edu":1,"gomountaineers.com":2,"western.edu":2,"westconnathletics.com":3,"wcsu.edu":3,"goleathernecks.com":1,"wiu.edu":1,"wkusports.com":1,"wku.edu":1,"wmubroncos.com":1,"wmich.edu":1,"wnegoldenbears.com":3,"wne.edu":3,"wnmumustangs.com":2,"wnmu.edu":2,"wouwolves.com":2,"wou.edu":2,"wwuvikings.com":2,"wwu.edu":2,"westfieldstateowls.com":3,"westfield.ma.edu":3,"wcbluejays.com":3,"wcmo.edu":3,"westminster.edu":3,"westminstergriffins.com":2,"westminsteru.edu":2,"athletics.westmont.edu":2,"westmont.edu":2,"athletics.wheaton.edu":3,"wheaton.edu":3,"wheatoncollegelyons.com":3,"wheatoncollege.edu":3,"wucardinals.com":2,"wheeling.edu":2,"whitman.edu":3,"wcpoets.com":3,"whittier.edu":3,"whitworthpirates.com":3,"whitworth.edu":3,"goshockers.com":1,"wichita.edu":1,"widenerpride.com":3,"widener.edu":3,"gowilkesu.com":3,"wilkes.edu":3,"willamette.prestosports.com":3,"willamette.edu":3,"tribeathletics.com":1,"wm.edu":1,"jewellcardinals.com":2,"jewell.edu":2,"wpupioneers.com":3,"wpunj.edu":3,"gopeacepacers.com":3,"peace.edu":3,"ephsports.williams.edu":3,"williams.edu":3,"athletics.wilmu.edu":2,"wilmu.edu":2,"wilmington.edu":3,"wilsonphoenix.com":3,"wilson.edu":3,"wingatebulldogs.com":2,"wingate.edu":2,"winonastatewarriors.com":2,"winona.edu":2,"wssurams.com":2,"wssu.edu":2,"winthropeagles.com":1,"winthrop.edu":1,"wlcsports.com":3,"wlc.edu":3,"blugolds.com":3,"uwec.edu":3,"greenbayphoenix.com":1,"uwgb.edu":1,"uwlathletics.com":3,"uwlax.edu":3,"uwbadgers.com":1,"wisc.edu":1,"mkepanthers.com":1,"uwm.edu":1,"uwoshkoshtitans.com":3,"uwosh.edu":3,"parksiderangers.com":2,"uwp.edu":2,"letsgopioneers.com":3,"uwplatt.edu":3,"uwrfsports.com":3,"uwrf.edu":3,"athletics.uwsp.edu":3,"uwsp.edu":3,"stoutbluedevils.com":3,"uwstout.edu":3,"uwsyellowjackets.com":3,"uwsuper.edu":3,"uwwsports.com":3,"uww.edu":3,"wittenbergtigers.com":3,"wittenberg.edu":3,"wofford.edu":1,"woosterathletics.com":3,"wooster.edu":3,"athletics.wpi.edu":3,"wpi.edu":3,"wsulancers.com":3,"worcester.edu":3,"wsuraiders.com":1,"wright.edu":1,"gowyo.com":1,"uwyo.edu":1,"goxavier.com":1,"xavier.edu":1,"yalebulldogs.com":1,"yale.edu":1,"yumacs.com":3,"yu.edu":3,"ycpspartans.com":3,"ycp.edu":3,"yorkathletics.com":3,"york.cuny.edu":3,"yhcathletics.com":2,"yhc.edu":2,"ysusports.com":1,"ysu.edu":1}''')
DIV_LABEL = {1: "NCAA D-I", 2: "NCAA D-II", 3: "NCAA D-III"}

def division_for(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    host = re.sub(r"^www\.", "", host)
    parts = host.split(".")
    for i in range(len(parts) - 1):
        d = NCAA_DIV.get(".".join(parts[i:]))
        if d:
            return DIV_LABEL.get(d, "")
    return ""

LEAGUE_SIGNS = [
    ("U SPORTS", r"usports\.ca|U\s?SPORTS|Canada West|canadawest\.org|\bOUA\b|oua\.ca|\bRSEQ\b|atlanticuniversitysport"),
    ("NJCAA", r"NJCAA|njcaa\.org"),
    ("NAIA", r"\bNAIA\b|naia\.org"),
    ("CCAA", r"\bCCAA\b|ccaa\.ca"),
]

def league_from_page(url):
    """Non-NCAA schools aren't in the NCAA directory. Their own athletics site
    names its governing body (a link to usports.ca, njcaa.org, its conference),
    so read the league from the page. Blank if the page doesn't say."""
    try:
        h, _ = fetch_page(url)
    except Exception:
        return ""
    best, n = "", 0
    for label, pat in LEAGUE_SIGNS:
        c = len(re.findall(pat, h))
        if c > n:
            best, n = label, c
    return best

def loadable_photo(url):
    """Some athletics CDNs (PrestoSports) refuse images embedded on another
    site when the URL carries resize parameters. The plain file redirects to
    an open image host, so resolve to that final address. Falls back to the
    original if nothing better is found."""
    if not url:
        return url
    tries = [url.split("?")[0], url] if "?" in url else [url]
    for t in tries:
        try:
            req = urllib.request.Request(t, headers={"Accept": "image/*", "User-Agent": BROWSER_UA})
            with urllib.request.urlopen(req, timeout=6) as r:
                if (r.headers.get("Content-Type") or "").startswith("image/"):
                    return r.geturl()
        except Exception:
            continue
    return url

# Official NCAA school name (letters only) -> athletics domain, same directory.
NCAA_HOSTS = json.loads(r'''{"abilenechristianuniversity":"acusports.com","adamsstateuniversity":"asugrizzlies.com","adelphiuniversity":"aupanthers.com","adriancollege":"adrianbulldogs.com","agnesscottcollege":"ascscotties.com","universityofakron":"gozips.com","universityofalabama":"rolltide.com","alabamaamuniversity":"aamusports.com","universityofalabamainhuntsville":"uahchargers.com","alabamastateuniversity":"bamastatesports.com","universityofalabamaatbirmingham":"uabsports.com","universityofalaskaanchorage":"goseawolves.com","universityofalaskafairbanks":"alaskananooks.com","universityatalbany":"ualbanysports.com","albanystateuniversitygeorgia":"asugoldenrams.com","albertusmagnuscollege":"albertusfalcons.com","albioncollege":"gobrits.com","albrightcollege":"albrightathletics.com","alcornstateuniversity":"alcornsports.com","alfredstatecollege":"alfredstateathletics.com","alfreduniversity":"gosaxons.com","alleghenycollege":"alleghenygators.com","allenuniversity":"auyellowjackets.com","almacollege":"almascots.com","alverniauniversity":"athletics.alvernia.edu","alvernocollege":"athletics.alverno.edu","americaninternationalcollege":"aicyellowjackets.com","americanuniversity":"aueagles.com","amherstcollege":"athletics.amherst.edu","andersonuniversityindiana":"athletics.anderson.edu","andersonuniversitysouthcarolina":"autrojans.com","angelostateuniversity":"angelosports.com","appalachianstateuniversity":"appstatesports.com","arcadiauniversity":"arcadiaknights.com","universityofarizona":"arizonawildcats.com","arizonastateuniversity":"sundevils.com","arkansasstateuniversity":"astateredwolves.com","arkansastechuniversity":"arkansastechsports.com","universityofarkansasfayetteville":"arkansasrazorbacks.com","universityofarkansasfortsmith":"uafortsmithlions.com","universityofarkansasmonticello":"uamsports.com","universityofarkansaspinebluff":"uapblionsroar.com","asburyuniversity":"asburyeagles.com","ashlanduniversity":"goashlandeagles.com","assumptionuniversity":"assumptiongreyhounds.com","auburnuniversity":"auburntigers.com","auburnuniversityatmontgomery":"aumathletics.com","augsburguniversity":"athletics.augsburg.edu","augustauniversity":"augustajags.com","augustanacollegeillinois":"athletics.augustana.edu","augustanauniversitysouthdakota":"goaugie.com","aurorauniversity":"athletics.aurora.edu","austincollege":"acroos.com","austinpeaystateuniversity":"letsgopeay.com","averettuniversity":"averettcougars.com","azusapacificuniversity":"athletics.apu.edu","babsoncollege":"babsonathletics.com","baldwinwallaceuniversity":"bwyellowjackets.com","ballstateuniversity":"ballstatesports.com","bardcollege":"bardathletics.com","barryuniversity":"gobarrybucs.com","bartoncollege":"bartonbulldogs.com","baruchcollege":"baruchathletics.com","batescollege":"gobatesbobcats.com","battenuniversity":"vwuathletics.com","bayloruniversity":"baylorbears.com","belhavenuniversity":"blazers.belhaven.edu","bellarmineuniversity":"athletics.bellarmine.edu","belmontabbeycollege":"abbeyathletics.com","belmontuniversity":"belmontbruins.com","beloitcollege":"beloit.edu","bemidjistateuniversity":"bsubeavers.com","benedictcollege":"benedicttigers.com","benedictineuniversityillinois":"benueagles.com","bentleyuniversity":"bentley.edu","bereacollege":"bereaathletics.com","berrycollege":"berryvikings.com","bethanycollegewestvirginia":"bethanybison.com","bethanylutherancollege":"blcvikings.com","betheluniversityminnesota":"athletics.bethel.edu","bethunecookmanuniversity":"bcuathletics.com","binghamtonuniversity":"bubearcats.com","biolauniversity":"athletics.biola.edu","blackhillsstateuniversity":"bhsuathletics.com","blackburncollege":"blackburnbeavers.com","bloomsburguniversityofpennsylvania":"bloomsburgathletics.com","bluefieldstateuniversity":"gobstate.com","blufftonuniversity":"blufftonbeavers.com","boisestateuniversity":"broncosports.com","bostoncollege":"bceagles.com","bostonuniversity":"goterriers.com","bowdoincollege":"bowdoin.edu","bowiestateuniversity":"bsubulldogs.com","bowlinggreenstateuniversity":"bgsufalcons.com","bradleyuniversity":"bradleybraves.com","brandeisuniversity":"brandeisjudges.com","brevardcollege":"bctornados.com","universityofbridgeport":"ubknights.com","bridgewatercollegevirginia":"bridgewatereagles.com","bridgewaterstateuniversity":"bsubears.com","brighamyounguniversity":"byucougars.com","stateuniversityofnewyorkatbrockport":"gobrockport.com","brooklyncollege":"brooklyncollegeathletics.com","brownuniversity":"brownbears.com","bryantuniversity":"bryantbulldogs.com","brynmawrcollege":"brynmawr.edu","bucknelluniversity":"bucknellbison.com","buenavistauniversity":"bvuathletics.com","buffalostatestateuniversityofnewyork":"buffalostateathletics.com","universityatbuffalothestateuniversityofnewyork":"ubbulls.com","butleruniversity":"butlersports.com","cairnuniversity":"cairnhighlanders.com","californiastatepolytechnicuniversitypomona":"broncoathletics.com","caldwelluniversity":"caldwellathletics.com","californiabaptistuniversity":"cbulancers.com","californialutheranuniversity":"clusports.com","californiapolytechnicstateuniversity":"gopoly.com","californiastateuniversitymontereybay":"otterathletics.com","californiastateuniversitybakersfield":"gorunners.com","californiastateuniversitychico":"chicowildcats.com","californiastateuniversitydominguezhills":"gotoros.com","californiastateuniversityeastbay":"eastbaypioneers.com","californiastateuniversityfresno":"gobulldogs.com","californiastateuniversityfullerton":"fullertontitans.com","californiastateuniversitynorthridge":"gomatadors.com","californiastateuniversitysacramento":"hornetsports.com","californiastateuniversitysanbernardino":"csusbathletics.com","californiastateuniversitystanislaus":"warriorathletics.com","californiastateuniversitylosangeles":"lagoldeneagles.com","californiastatepolytechnicuniversityhumboldt":"humboldtathletics.com","californiastateuniversitysanmarcos":"csusmcougars.com","pennsylvaniawesternuniversitycalifornia":"calvulcans.com","universityofcaliforniamerced":"ucmercedbobcats.com","universityofcaliforniaberkeley":"calbears.com","universityofcaliforniadavis":"ucdavisaggies.com","universityofcaliforniairvine":"ucirvinesports.com","universityofcalifornialosangeles":"uclabruins.com","universityofcaliforniariverside":"gohighlanders.com","universityofcaliforniasandiego":"ucsdtritons.com","universityofcaliforniasantabarbara":"ucsbgauchos.com","universityofcaliforniasantacruz":"goslugs.com","californiainstituteoftechnology":"gocaltech.com","calvinuniversity":"calvinknights.com","cameronuniversity":"cameronaggies.com","campbelluniversity":"gocamels.com","canisiusuniversity":"gogriffs.com","stateuniversityofnewyorkatcanton":"rooathletics.com","capitaluniversity":"capital.edu","carletoncollege":"apps.carleton.edu","carlowuniversity":"athletics.carlow.edu","carnegiemellonuniversity":"athletics.cmu.edu","carrolluniversitywisconsin":"gopios.com","carsonnewmanuniversity":"cneagles.com","carthagecollege":"athletics.carthage.edu","casewesternreserveuniversity":"athletics.case.edu","catawbacollege":"catawbaathletics.com","catholicuniversity":"catholicathletics.com","cedarcrestcollege":"cedarcrestathletics.com","cedarvilleuniversity":"yellowjackets.cedarville.edu","centenarycollegelouisiana":"gocentenary.com","centenaryuniversitynewjersey":"centenarycyclones.com","universityofcentralarkansas":"ucasports.com","centralcollegeiowa":"central.edu","centralconnecticutstateuniversity":"ccsubluedevils.com","universityofcentralflorida":"ucfknights.com","centralmichiganuniversity":"cmuchippewas.com","universityofcentralmissouri":"ucmathletics.com","universityofcentraloklahoma":"bronchosports.com","centralstateuniversity":"maraudersports.com","centralwashingtonuniversity":"wildcatsports.com","centrecollege":"centrecolonels.com","chadronstatecollege":"chadroneagles.com","chaminadeuniversity":"goswords.com","chapmanuniversity":"chapmanathletics.com","collegeofcharlestonsouthcarolina":"cofcsports.com","universityofcharlestonwestvirginia":"ucgoldeneagles.com","charlestonsouthernuniversity":"csusports.com","chathamuniversity":"gochathamcougars.com","chestnuthillcollege":"griffinathletics.com","universityofchicago":"athletics.uchicago.edu","chicagostateuniversity":"gocsucougars.com","chowanuniversity":"gocuhawks.com","christianbrothersuniversity":"cbubucs.com","christophernewportuniversity":"cnusports.com","universityofcincinnati":"gobearcats.com","thecitadel":"citadelsports.com","thecitycollegeofnewyork":"ccnyathletics.com","claflinuniversity":"athletics.claflin.edu","claremontmckennaharveymuddscrippscolleges":"cmsathletics.org","pennsylvaniawesternuniversityclarion":"clariongoldeneagles.com","clarkatlantauniversity":"clarkatlantasports.com","clarkuniversitymassachusetts":"clarkathletics.com","clarksonuniversity":"clarksonathletics.com","claytonstateuniversity":"claytonstatesports.com","clemsonuniversity":"clemsontigers.com","clevelandstateuniversity":"csuvikings.com","coastalcarolinauniversity":"goccusports.com","stateuniversityofnewyorkatcobleskill":"fightingtigers.cobleskill.edu","coecollege":"kohawkathletics.com","cokeruniversity":"cokercobras.com","colbycollege":"colby.edu","colbysawyercollege":"colby-sawyerathletics.com","colgateuniversity":"gocolgateraiders.com","universityofcoloradoboulder":"cubuffs.com","coloradochristianuniversity":"ccucougars.com","coloradocollege":"cctigers.com","universityofcoloradocoloradosprings":"gomountainlions.com","coloradomesauniversity":"cmumavericks.com","coloradoschoolofmines":"minesathletics.com","coloradostateuniversitypueblo":"gothunderwolves.com","coloradostateuniversity":"csurams.com","columbiauniversitybarnardcollege":"gocolumbialions.com","columbusstateuniversity":"csucougars.com","concorduniversity":"cumountainlions.com","concordiacollegemoorhead":"gocobbers.com","concordiauniversitychicago":"cucougars.com","concordiauniversityirvine":"cuigoldeneagles.com","concordiauniversitytexas":"athletics.concordia.edu","concordiauniversitywisconsin":"cuwfalcons.com","concordiauniversitystpaul":"cspbears.com","universityofconnecticut":"uconnhuskies.com","connecticutcollege":"camelathletics.com","converseuniversity":"govalkyries.com","coppinstateuniversity":"coppinstatesports.com","cornellcollege":"cornellrams.com","cornelluniversity":"cornellbigred.com","stateuniversityofnewyorkatcortland":"cortland.edu","covenantcollege":"athletics.covenant.edu","creightonuniversity":"gocreighton.com","crowncollegeminnesota":"athletics.crown.edu","currycollege":"curryathletics.com","dyouvilleuniversity":"athletics.dyc.edu","daemenuniversity":"daemenwildcats.com","universityofdallas":"udallasathletics.com","dallasbaptistuniversity":"dbupatriots.com","dartmouthcollege":"dartmouthsports.com","davenportuniversity":"dupanthers.com","davidsoncollege":"davidsonwildcats.com","daviselkinscollege":"senatornation.com","universityofdayton":"daytonflyers.com","deancollege":"deanbulldogs.com","universityofdelaware":"bluehens.com","delawarestateuniversity":"dsuhornets.com","delawarevalleyuniversity":"delval.edu","stateuniversityofnewyorkatdelhi":"delhibroncos.com","deltastateuniversity":"gostatesmen.com","denisonuniversity":"denisonbigred.com","universityofdenver":"denverpioneers.com","depauluniversity":"depaulbluedemons.com","depauwuniversity":"depauwtigers.com","desalesuniversity":"athletics.desales.edu","universityofdetroitmercy":"detroittitans.com","dickinsoncollege":"dickinsonathletics.com","universityofthedistrictofcolumbia":"udcfirebirds.com","dominicanuniversityofcalifornia":"dominicanathletics.com","dominicanuniversityillinois":"dustars.com","dominicanuniversitynewyork":"chargerathletics.com","drakeuniversity":"godrakebulldogs.com","drewuniversity":"drewrangers.com","drexeluniversity":"drexeldragons.com","druryuniversity":"drurypanthers.com","universityofdubuque":"dbq.edu","dukeuniversity":"goduke.com","duquesneuniversity":"goduquesne.com","earlhamcollege":"goearlham.com","eastcarolinauniversity":"ecupirates.com","eastcentraluniversity":"ecutigers.com","eaststroudsburguniversityofpennsylvania":"esuwarriors.com","easttennesseestateuniversity":"etsubucs.com","easttexasamuniversity":"lionathletics.com","easttexasbaptistuniversity":"goetbutigers.com","easternconnecticutstateuniversity":"gowarriorathletics.com","easternillinoisuniversity":"eiupanthers.com","easternkentuckyuniversity":"ekusports.com","easternmennoniteuniversity":"emuroyals.com","easternmichiganuniversity":"emueagles.com","easternnewmexicouniversity":"goeasternathletics.com","easternuniversity":"goeasterneagles.com","easternwashingtonuniversity":"goeags.com","eckerdcollege":"eckerdtritons.com","edgewooduniversity":"edgewoodeagles.com","pennsylvaniawesternuniversityedinboro":"gofightingscots.com","edwardwatersuniversity":"ewutigerpride.com","elizabethcitystateuniversity":"ecsuvikings.com","elizabethtowncollege":"etownbluejays.com","elmhurstuniversity":"elmhurstbluejays.com","elmiracollege":"athletics.elmira.edu","elmscollege":"ecblazers.com","elonuniversity":"elonphoenix.com","embryriddleaeronauticaluniversityflorida":"erauathletics.com","emersoncollege":"emersonlions.com","emmanueluniversitygeorgia":"goeclions.com","emmanuelcollegemassachusetts":"goecsaints.com","emoryhenryuniversity":"gowasps.com","emoryuniversity":"emoryathletics.com","emporiastateuniversity":"esuhornets.com","endicottcollege":"ecgulls.com","erskinecollege":"erskinesports.com","eurekacollege":"eurekareddevils.com","universityofevansville":"gopurpleaces.com","fairfielduniversity":"fairfieldstags.com","fairleighdickinsonuniversityflorham":"fdudevils.com","fairleighdickinsonuniversitymetropolitancampus":"fduknights.com","fairmontstateuniversity":"fightingfalcons.com","farmingdalestatecollege":"farmingdalesports.com","fayettevillestateuniversity":"fsubroncos.com","felicianuniversity":"felicianuathletics.com","ferrisstateuniversity":"ferrisstatebulldogs.com","ferrumcollege":"ferrumpanthers.com","universityoffindlay":"findlayoilers.com","fitchburgstateuniversity":"fitchburgfalcons.com","flaglercollege":"flaglerathletics.com","universityofflorida":"floridagators.com","floridaamuniversity":"famuathletics.com","floridaatlanticuniversity":"fausports.com","floridagulfcoastuniversity":"fgcuathletics.com","floridainstituteoftechnology":"floridatechsports.com","floridainternationaluniversity":"fiusports.com","floridasoutherncollege":"fscmocs.com","floridastateuniversity":"seminoles.com","fordhamuniversity":"fordhamsports.com","forthaysstateuniversity":"fhsuathletics.com","fortlewiscollege":"goskyhawks.com","fortvalleystateuniversity":"fvsusports.com","framinghamstateuniversity":"fsurams.com","francismarionuniversity":"fmupatriots.com","franciscanuniversityofsteubenville":"franciscanathletics.com","franklinmarshallcollege":"godiplomats.com","franklincollege":"franklingrizzlies.com","franklinpierceuniversity":"fpuravens.com","thestateuniversityofnewyorkatfredonia":"fredoniabluedevils.com","fresnopacificuniversity":"fpuathletics.com","frostburgstateuniversity":"frostburgsports.com","furmanuniversity":"furmanpaladins.com","gallaudetuniversity":"gallaudetbison.com","gannonuniversity":"gannonsports.com","gardnerwebbuniversity":"gwusports.com","stateuniversityofnewyorkatgeneseo":"geneseoknights.com","genevacollege":"athletics.geneva.edu","georgefoxuniversity":"gfubruins.com","georgemasonuniversity":"gomason.com","georgewashingtonuniversity":"gwsports.com","georgetownuniversity":"guhoyas.com","universityofgeorgia":"georgiadogs.com","georgiacollege":"gcsubobcats.com","georgiainstituteoftechnology":"ramblinwreck.com","georgiasouthernuniversity":"gseagles.com","georgiasouthwesternstateuniversity":"gswcanes.com","georgiastateuniversity":"georgiastatesports.com","georgiancourtuniversity":"gculions.com","gettysburgcollege":"gettysburgsports.com","glenvillestateuniversity":"gscpioneers.com","goldeybeacomcollege":"gbcathletics.com","gonzagauniversity":"gozags.com","gordoncollege":"athletics.gordon.edu","gouchercollege":"athletics.goucher.edu","gramblingstateuniversity":"gsutigers.com","grandcanyonuniversity":"gculopes.com","grandvalleystateuniversity":"gvsulakers.com","greensborocollege":"greensborocollegesports.com","greenvilleuniversity":"greenville.edu","grinnellcollege":"pioneers.grinnell.edu","grovecitycollege":"athletics.gcc.edu","guilfordcollege":"guilford.edu","gustavusadolphuscollege":"gustavus.edu","gwyneddmercyuniversity":"gwyneddathletics.com","hamiltoncollege":"hamilton.edu","hamlineuniversity":"hamlineathletics.com","hampdensydneycollege":"hscathletics.com","hamptonuniversity":"hamptonpirates.com","hanovercollege":"athletics.hanover.edu","hardinsimmonsuniversity":"hsuathletics.com","hardinguniversity":"hardingsports.com","universityofhartford":"hartfordhawks.com","hartwickcollege":"hartwickhawks.com","harvarduniversity":"gocrimson.com","haverfordcollege":"haverfordathletics.com","universityofhawaiimanoa":"hawaiiathletics.com","universityofhawaiiathilo":"hiloathletics.com","hawaiipacificuniversity":"hpusharks.com","heidelberguniversity":"bergathletics.com","hendersonstateuniversity":"hsusports.com","hendrixcollege":"hendrixwarriors.com","highpointuniversity":"highpointpanthers.com","hilbertcollege":"hilberthawks.com","hillsdalecollege":"hillsdalechargers.com","hiramcollege":"hiramterriers.com","hobartandwilliamsmithcolleges":"hwsathletics.com","hofstrauniversity":"gohofstra.com","hollinsuniversity":"hollinssports.com","collegeoftheholycross":"goholycross.com","holyfamilyuniversity":"athletics.holyfamily.edu","hoodcollege":"hoodathletics.com","hopecollege":"athletics.hope.edu","houghtonuniversity":"athletics.houghton.edu","universityofhouston":"uhcougars.com","houstonchristianuniversity":"hcuhuskies.com","howardpayneuniversity":"hpusports.com","howarduniversity":"hubison.com","huntercollege":"huntercollegeathletics.com","huntingdoncollege":"huntingdonhawks.com","hussonuniversity":"hussoneagles.com","universityofidaho":"govandals.com","idahostateuniversity":"isubengals.com","illinoiscollege":"illinoiscollegeathletics.com","illinoisinstituteoftechnology":"illinoistechathletics.com","illinoisstateuniversity":"goredbirds.com","illinoiswesleyanuniversity":"iwusports.com","universityofillinoischicago":"uicflames.com","universityofillinoisspringfield":"uisprairiestars.com","universityofillinoisurbanachampaign":"fightingillini.com","immaculatauniversity":"gomightymacs.com","universityoftheincarnateword":"uiwcardinals.com","indianauniversityindianapolis":"iuindyjags.com","indianastateuniversity":"gosycamores.com","indianauniversityofpennsylvania":"iupathletics.com","indianauniversitybloomington":"iuhoosiers.com","universityofindianapolis":"uindyathletics.com","ionauniversity":"ionagaels.com","universityofiowa":"hawkeyesports.com","iowastateuniversity":"cyclones.com","ithacacollege":"athletics.ithaca.edu","jacksonstateuniversity":"gojsutigers.com","jacksonvillestateuniversity":"jaxstatesports.com","jacksonvilleuniversity":"judolphins.com","jamesmadisonuniversity":"jmusports.com","universityofjamestown":"jimmiepride.com","jessupuniversity":"jessupathletics.com","johncarrolluniversity":"jcusports.com","johnjaycollegeofcriminaljustice":"johnjayathletics.com","johnshopkinsuniversity":"hopkinssports.com","johnsonwalesuniversityprovidence":"providence.jwuathletics.com","johnsonwalesuniversitycharlotte":"charlotte.jwuathletics.com","johnsoncsmithuniversity":"goldenbullsports.com","juniatacollege":"juniatasports.net","kalamazoocollege":"hornets.kzoo.edu","universityofkansas":"kuathletics.com","kansasstateuniversity":"kstatesports.com","keanuniversity":"keanathletics.com","keenestatecollege":"keeneowls.com","kennesawstateuniversity":"ksuowls.com","kentstateuniversity":"kentstatesports.com","universityofkentucky":"ukathletics.com","kentuckystateuniversity":"ksuthorobreds.com","kentuckywesleyancollege":"kwcpanthers.com","kenyoncollege":"athletics.kenyon.edu","keukacollege":"keukaathletics.com","keystonecollege":"gokcgiants.com","kinguniversity":"kingtornado.com","kingscollegepennsylvania":"kings.edu","knoxcollege":"prairiefire.knox.edu","kutztownuniversityofpennsylvania":"kubears.com","larocheuniversity":"larochesports.com","lasalleuniversity":"goexplorers.com","universityoflaverne":"leopardathletics.com","lafayettecollege":"goleopards.com","lagrangecollege":"lagrangepanthers.com","lakeeriecollege":"lakeeriestorm.com","lakeforestcollege":"goforesters.com","lakesuperiorstateuniversity":"lssulakers.com","lakelanduniversity":"lakelandmuskies.com","lamaruniversity":"lamarcardinals.com","lancasterbiblecollege":"lbcchargers.com","landeruniversity":"landerbearcats.com","lanecollege":"golcdragons.com","laselluniversity":"laserpride.lasell.edu","lawrenceuniversity":"vikings.lawrence.edu","lemoynecollege":"lemoynedolphins.com","lebanonvalleycollege":"godutchmen.com","leeuniversity":"leeuflames.com","leesmcraecollege":"lmcbobcats.com","lehighuniversity":"lehighsports.com","lehmancollege":"lehmanathletics.com","lemoyneowencollege":"athletics.loc.edu","lenoirrhyneuniversity":"lrbears.com","lesleyuniversity":"lesleyathletics.com","letourneauuniversity":"letuathletics.com","lewisclarkcollege":"golcathletics.com","lewisuniversity":"lewisflyers.com","libertyuniversity":"libertyflames.com","lincolnmemorialuniversity":"lmurailsplitters.com","lincolnuniversitymissouri":"lubluetigers.com","lincolnuniversitypennsylvania":"lulions.com","lindenwooduniversity":"lindenwoodlions.com","linfielduniversity":"golinfieldwildcats.com","lipscombuniversity":"lipscombsports.com","livingstonecollege":"bluebearathletics.com","lockhavenuniversityofpennsylvania":"lockhavenathletics.com","longbeachstateuniversity":"longbeachstate.com","longislanduniversity":"liuathletics.com","longwooduniversity":"longwoodlancers.com","lorascollege":"duhawks.com","louisianastateuniversity":"lsusports.net","louisianatechuniversity":"latechsports.com","universityoflouisianaatlafayette":"ragincajuns.com","universityoflouisianamonroe":"ulmwarhawks.com","universityoflouisville":"gocards.com","loyolamarymountuniversity":"lmulions.com","loyolauniversitychicago":"loyolaramblers.com","loyolauniversitymaryland":"loyolagreyhounds.com","lubbockchristianuniversity":"lcuchaps.com","luthercollege":"sports.luther.edu","lycomingcollege":"lycomingathletics.com","universityoflynchburg":"lynchburgsports.com","lynnuniversity":"lynnfightingknights.com","lyoncollege":"lyonscots.com","macalestercollege":"macalester.edu","mainemaritimeacademy":"marinersports.org","universityofmaine":"goblackbears.com","universityofmainefarmington":"goumfbeavers.com","universityofmaineatpresqueisle":"owls.umpi.edu","maloneuniversity":"malonepioneers.com","manchesteruniversity":"muspartans.com","manhattanuniversity":"gojaspers.com","manhattanvilleuniversity":"govaliants.com","mansfielduniversityofpennsylvania":"gomounties.com","maranathabaptistuniversity":"mbusabercats.com","marianuniversitywisconsin":"sabreathletics.com","mariettacollege":"pioneers.marietta.edu","maristuniversity":"goredfoxes.com","stateuniversityofnewyorkmaritimecollege":"maritimeathletics.com","marquetteuniversity":"gomarquette.com","marshilluniversity":"marshilllions.com","marshalluniversity":"herdzone.com","martinluthercollege":"mlcknights.com","universityofmary":"goumary.com","marybaldwinuniversity":"marybaldwinathletics.com","universityofmaryhardinbaylor":"umhb.edu","universityofmarywashington":"umweagles.com","universityofmarylandeasternshore":"umeshawksports.com","universityofmarylandbaltimorecounty":"umbcretrievers.com","universityofmarylandcollegepark":"umterps.com","marymountuniversityvirginia":"marymountsaints.com","maryvillecollegetennessee":"mcscots.com","maryvilleuniversityofsaintlouis":"maryvillesaints.com","marywooduniversity":"marywoodpacers.com","massachusettscollegeofliberalarts":"athletics.mcla.edu","massachusettsinstituteoftechnology":"mitathletics.com","massachusettsmaritimeacademy":"mmabucs.com","universityofmassachusettsamherst":"umassathletics.com","universityofmassachusettsboston":"beaconsathletics.com","universityofmassachusettsdartmouth":"corsairathletics.com","universityofmassachusettslowell":"goriverhawks.com","mcdanielcollege":"mcdaniel.edu","mckendreeuniversity":"mckbearcats.com","mcmurryuniversity":"mcmurrysports.com","mcneesestateuniversity":"mcneesesports.com","medgareverscollege":"mecathletics.com","universityofmemphis":"gotigersgo.com","menlocollege":"menloathletics.com","merceruniversity":"mercerbears.com","mercyuniversity":"mercyathletics.com","mercyhurstuniversity":"hurstathletics.com","meredithcollege":"goavengingangels.com","merrimackcollege":"merrimackathletics.com","messiahuniversity":"gomessiah.com","methodistuniversity":"mumonarchs.com","metropolitanstateuniversityofdenver":"roadrunnersathletics.com","universityofmiamiflorida":"miamihurricanes.com","miamiuniversityohio":"miamiredhawks.com","universityofmichigan":"mgoblue.com","michiganstateuniversity":"msuspartans.com","michigantechnologicaluniversity":"michigantechhuskies.com","middlegeorgiastateuniversity":"mgaknights.com","middletennesseestateuniversity":"goblueraiders.com","middleburycollege":"middlebury.edu","midwesternstateuniversity":"msumustangs.com","milescollege":"milesgoldenbears.com","millersvilleuniversityofpennsylvania":"millersvilleathletics.com","millikinuniversity":"athletics.millikin.edu","millsapscollege":"gomajors.com","milwaukeeschoolofengineering":"go-raiders.com","minnesotastateuniversitymankato":"msumavericks.com","minnesotastateuniversitymoorhead":"msumdragons.com","universityofminnesotacrookston":"goldeneaglesports.com","universityofminnesotaduluth":"umdbulldogs.com","universityofminnesotatwincities":"gophersports.com","universityofminnesotamorris":"morriscougars.com","minotstateuniversity":"msubeavers.com","misericordiauniversity":"misericordia.edu","universityofmississippi":"olemisssports.com","mississippichristianuniversity":"gochoctaws.com","mississippistateuniversity":"hailstate.com","mississippiuniversityforwomen":"owlsathletics.com","mississippivalleystateuniversity":"mvsusports.com","missouriuniversityofscienceandtechnology":"minerathletics.com","missourisouthernstateuniversity":"mssulions.com","missouristateuniversity":"missouristatebears.com","missouriwesternstateuniversity":"gogriffons.com","universityofmissouricolumbia":"mutigers.com","universityofmissourikansascity":"kcroos.com","universityofmissouristlouis":"umsltritons.com","mitchellcollege":"mitchellathletics.com","molloyuniversity":"molloylions.com","monmouthcollegeillinois":"monmouthscots.com","monmouthuniversity":"monmouthhawks.com","universityofmontana":"gogriz.com","montanastateuniversitybillings":"msubsports.com","montanastateuniversitybozeman":"msubobcats.com","montclairstateuniversity":"montclairathletics.com","universityofmontevallo":"montevallofalcons.com","moravianuniversity":"moraviansports.com","moreheadstateuniversity":"msueagles.com","morehousecollege":"morehouseathletics.com","morganstateuniversity":"morganstatebears.com","stateuniversityofnewyorkatmorrisville":"morrisvillemustangs.com","mountaloysiuscollege":"mountieathletics.com","mountholyokecollege":"mtholyoke.edu","universityofmountolive":"umotrojans.com","mountstjosephuniversity":"msjlions.com","universityofmountsaintvincent":"umsvathletics.com","mountsaintmarycollegenewyork":"msmcknights.com","mountstmarysuniversity":"mountathletics.com","universityofmountunion":"athletics.mountunion.edu","muhlenbergcollege":"muhlenbergsports.com","murraystateuniversity":"goracers.com","muskingumuniversity":"fightingmuskies.com","nazarethuniversity":"nazathletics.com","universityofnebraskaatomaha":"omavs.com","nebraskawesleyanuniversity":"nwusports.com","universityofnebraskaatkearney":"lopers.com","universityofnebraskalincoln":"huskers.com","neumannuniversity":"neumannathletics.com","universityofnevadalasvegas":"unlvrebels.com","universityofnevadareno":"nevadawolfpack.com","universityofnewengland":"athletics.une.edu","newenglandcollege":"athletics.nec.edu","universityofnewhampshire":"unhwildcats.com","universityofnewhaven":"newhavenchargers.com","newjerseyinstituteoftechnology":"njithighlanders.com","thecollegeofnewjersey":"tcnjathletics.com","universityofnewmexico":"golobos.com","newmexicohighlandsuniversity":"nmhuathletics.com","newmexicostateuniversity":"nmstatesports.com","lsuneworleans":"unoprivateers.com","stateuniversityofnewyorkatnewpaltz":"nphawks.com","newyorkuniversity":"gonyuathletics.com","newberrycollege":"newberrywolves.com","newmanuniversity":"newmanjets.com","niagarauniversity":"purpleeagles.com","nichollsstateuniversity":"geauxcolonels.com","nicholscollege":"nicholsathletics.com","norfolkstateuniversity":"nsuspartans.com","universityofnorthalabama":"roarlions.com","universityofnorthcarolinaasheville":"uncabulldogs.com","northcarolinaatstateuniversity":"ncataggies.com","northcarolinacentraluniversity":"nccueaglepride.com","northcarolinastateuniversity":"gopack.com","northcarolinawesleyanuniversity":"ncwsports.com","universityofnorthcarolinawilmington":"uncwsports.com","universityofnorthcarolinachapelhill":"goheels.com","theuniversityofnorthcarolinaatcharlotte":"charlotte49ers.com","theuniversityofnorthcarolinaatgreensboro":"uncgspartans.com","universityofnorthcarolinaatpembroke":"uncpbraves.com","northcentralcollege":"northcentralcardinals.com","northcentraluniversity":"ncurams.com","universityofnorthdakota":"fightinghawks.com","northdakotastateuniversity":"gobison.com","universityofnorthflorida":"unfospreys.com","universityofnorthgeorgia":"ungathletics.com","northgreenvilleuniversity":"nguathletics.com","northparkuniversity":"northpark.edu","universityofnorthtexas":"meangreensports.com","northeasternstateuniversity":"goriverhawksgo.com","northeasternuniversity":"nuhuskies.com","northernarizonauniversity":"nauathletics.com","universityofnortherncolorado":"uncbears.com","northernillinoisuniversity":"niuhuskies.com","universityofnortherniowa":"unipanthers.com","northernkentuckyuniversity":"nkunorse.com","northernmichiganuniversity":"nmuwildcats.com","northernstateuniversity":"nsuwolves.com","northwestmissouristateuniversity":"bearcatsports.com","northwestnazareneuniversity":"nnusports.com","northwesternoklahomastateuniversity":"riderangersride.com","northwesternstateuniversity":"nsudemons.com","northwesternuniversity":"nusports.com","universityofnorthwesternstpaul":"unweagles.com","northwooduniversity":"gonorthwood.com","norwichuniversity":"norwichathletics.com","universityofnotredame":"fightingirish.com","notredameofmarylanduniversity":"notredamegators.com","novasoutheasternuniversity":"nsusharks.com","oaklanduniversity":"goldengrizzlies.com","oberlincollege":"goyeo.com","occidentalcollege":"oxyathletics.com","oglethorpeuniversity":"gopetrels.com","ohiodominicanuniversity":"ohiodominicanpanthers.com","ohionorthernuniversity":"onusports.com","theohiostateuniversity":"ohiostatebuckeyes.com","ohiouniversity":"ohiobobcats.com","ohiowesleyanuniversity":"battlingbishops.com","universityofoklahoma":"soonersports.com","oklahomabaptistuniversity":"obubison.com","oklahomachristianuniversity":"oceagles.com","oklahomastateuniversity":"okstate.com","olddominionuniversity":"odusports.com","theuniversityofolivet":"olivetcomets.com","stateuniversityofnewyorkatoneonta":"oneontaathletics.com","oralrobertsuniversity":"oruathletics.com","universityoforegon":"goducks.com","oregonstateuniversity":"osubeavers.com","stateuniversityofnewyorkatoswego":"oswegolakers.com","otterbeinuniversity":"otterbeincardinals.com","ouachitabaptistuniversity":"obutigers.com","universityoftheozarksarkansas":"uofoathletics.com","paceuniversity":"paceuathletics.com","universityofthepacific":"pacifictigers.com","pacificlutheranuniversity":"golutes.com","pacificuniversityoregon":"goboxers.com","palmbeachatlanticuniversity":"pbasailfish.com","pennsylvaniacollegeoftechnology":"athletics.pct.edu","pennstateuniversityaltoona":"psaltoonalions.com","pennsylvaniastateuniveriethebehrendcollege":"psblions.com","pennstateharrisburg":"athletics.hbg.psu.edu","pennstateberkscollege":"psuberksathletics.com","universityofpennsylvania":"pennathletics.com","pennstateuniversityabington":"abingtonsports.com","pennstatebrandywine":"psubrandywineathletics.com","pennsylvaniastateuniversity":"gopsusports.com","pepperdineuniversity":"pepperdinewaves.com","pfeifferuniversity":"gofalconsports.com","piedmontuniversity":"piedmontlions.com","pittsburgstateuniversity":"pittstategorillas.com","universityofpittsburgh":"pittsburghpanthers.com","universityofpittsburghbradford":"athletics.pittbradford.org","universityofpittsburghgreensburg":"pittgreensburgathletics.com","universityofpittsburghjohnstown":"pittjohnstownathletics.com","plattsburghstateuniversityofnewyork":"gocardinalsports.com","plymouthstateuniversity":"athletics.plymouth.edu","pointlomanazareneuniversity":"plnusealions.com","pointparkuniversity":"pointparksports.com","stateuniversityofnewyorkpolytechnicinstitute":"wildcats.sunypoly.edu","pomonapitzercolleges":"sagehens.com","universityofportland":"portlandpilots.com","portlandstateuniversity":"goviks.com","postuniversity":"posteagles.com","stateuniversityofnewyorkatpotsdam":"potsdambears.com","prairieviewamuniversity":"pvpanthers.com","prattinstitute":"goprattgo.com","presbyteriancollege":"gobluehose.com","princetonuniversity":"goprincetontigers.com","principiacollege":"principiaathletics.com","providencecollege":"friars.com","universityofpuertoricobayamon":"uprb.edu","universityofpuertoricomayaguez":"uprm.edu","universityofpuertoricoriopiedras":"estudiantes.uprrp.edu","universityofpugetsound":"loggerathletics.com","purchasecollegestateuniversityofnewyork":"purchasecollegeathletics.com","purdueuniversityfortwayne":"gomastodons.com","purdueuniversity":"purduesports.com","purdueuniversitynorthwest":"pnwathletics.com","queenscollegenewyork":"queensknights.com","queensuniversityofcharlotte":"queensathletics.com","quincyuniversity":"quhawks.com","quinnipiacuniversity":"gobobcats.com","radforduniversity":"radfordathletics.com","ramapocollege":"ramapoathletics.com","randolphcollege":"randolphwildcats.com","randolphmaconcollege":"rmcathletics.com","universityofredlands":"goredlands.com","regentuniversity":"regentroyals.com","regiscollegemassachusetts":"goregispride.com","regisuniversitycolorado":"regisrangers.com","rensselaerpolytechnicinstitute":"rpiathletics.com","universityofrhodeisland":"gorhody.com","rhodeislandcollege":"goanchormen.com","rhodescollege":"rhodeslynx.com","riceuniversity":"riceowls.com","universityofrichmond":"richmondspiders.com","rideruniversity":"gobroncs.com","riponcollege":"riponredhawks.com","rivieruniversity":"rivierathletics.com","roanokecollege":"maroons.roanoke.edu","robertmorrisuniversity":"rmucolonials.com","robertswesleyanuniversity":"robertsredhawks.com","universityofrochester":"rochester.edu","rochesterinstituteoftechnology":"ritathletics.com","rockforduniversity":"rockfordregents.com","rockhurstuniversity":"rockhursthawks.com","rogerwilliamsuniversity":"rwuhawks.com","rogersstateuniversity":"rsuhillcats.com","rollinscollege":"rollinssports.com","rooseveltuniversity":"rooseveltlakers.com","rosehulmaninstituteoftechnology":"rose-hulman.edu","rowanuniversity":"rowanathletics.com","russellsagecollege":"sagegators.com","rutgersthestateunivofnewjerseycamden":"scarletraptors.com","rutgersthestateunivofnewjerseynewark":"rutgersnewarkathletics.com","rutgersthestateuniversityofnewjerseynewbrunswick":"scarletknights.com","sacredheartuniversity":"sacredheartpioneers.com","saginawvalleystateuniversity":"svsucardinals.com","collegeofsaintbenedict":"gobennies.com","saintelizabethuniversity":"seueagles.com","saintfrancisuniversity":"sfuathletics.com","universityofsaintjosephconnecticut":"usjbluejays.com","saintjosephscollegemaine":"gomonks.com","salemcollegenorthcarolina":"salem.edu","salemstateuniversity":"salemstatevikings.com","salemuniversitywestvirginia":"salemtigers.com","salisburyuniversity":"suseagulls.com","salvereginauniversity":"salveathletics.com","samhoustonstateuniversity":"gobearkats.com","samforduniversity":"samfordsports.com","universityofsandiego":"usdtoreros.com","sandiegostateuniversity":"goaztecs.com","universityofsanfrancisco":"usfdons.com","sanfranciscostateuniversity":"sfstategators.com","sanjosestateuniversity":"sjsuspartans.com","santaclarauniversity":"santaclarabroncos.com","sarahlawrencecollege":"gogryphons.com","savannahstateuniversity":"ssuathletics.com","schreineruniversity":"schreinermountaineers.com","universityofscranton":"athletics.scranton.edu","seattlepacificuniversity":"spufalcons.com","seattleuniversity":"goseattleu.com","setonhalluniversity":"shupirates.com","setonhilluniversity":"setonhill.edu","universityofthesouth":"sewaneetigers.com","shawuniversity":"shawbears.com","shawneestateuniversity":"ssubears.com","shenandoahuniversity":"suhornets.com","shepherduniversity":"shepherdrams.com","shippensburguniversityofpennsylvania":"shipraiders.com","shorteruniversity":"goshorterhawks.com","sienauniversity":"sienasaints.com","simmonsuniversity":"athletics.simmons.edu","simonfraseruniversity":"athletics.sfu.ca","simpsoncollege":"simpsonathletics.com","universityofsiouxfalls":"usfcougars.com","skidmorecollege":"skidmoreathletics.com","slipperyrockuniversityofpennsylvania":"rockathletics.com","smithcollege":"gosmithbears.com","sonomastateuniversity":"sonomaseawolves.com","universityofsouthalabama":"usajaguars.com","universityofsouthcarolinacolumbia":"gamecocksonline.com","universityofsouthcarolinaaiken":"pacersports.com","universityofsouthcarolinabeaufort":"uscbathletics.com","southcarolinastateuniversity":"scsuathletics.com","universityofsouthcarolinaupstate":"upstatespartans.com","universityofsouthdakota":"goyotes.com","southdakotaschoolofminestechnology":"gorockers.com","southdakotastateuniversity":"gojacks.com","universityofsouthflorida":"gousfbulls.com","southeastmissouristateuniversity":"semoredhawks.com","southeasternlouisianauniversity":"lionsports.net","southeasternoklahomastateuniversity":"gosoutheastern.com","southernarkansasuniversity":"muleriderathletics.com","universityofsoutherncalifornia":"usctrojans.com","southernconnecticutstateuniversity":"scsuowls.com","southernillinoisuniversityatcarbondale":"siusalukis.com","southernillinoisuniversityedwardsville":"siuecougars.com","universityofsouthernindiana":"usiscreamingeagles.com","universityofsouthernmaine":"southernmainehuskies.com","southernmethodistuniversity":"smumustangs.com","theuniversityofsouthernmississippi":"southernmiss.com","southernnazareneuniversity":"snuathletics.com","southernnewhampshireuniversity":"snhupenmen.com","southernuniversitybatonrouge":"gojagsports.com","southernutahuniversity":"suutbirds.com","southernvirginiauniversity":"knightathletics.com","southernwesleyanuniversity":"swuathletics.com","southwestbaptistuniversity":"sbubearcats.com","southwestminnesotastateuniversity":"smsumustangs.com","southwesternoklahomastateuniversity":"swosuathletics.com","southwesternuniversitytexas":"southwesternpirates.com","spaldinguniversity":"spaldingathletics.com","springhillcollege":"shcbadgers.com","springfieldcollege":"springfield.edu","saintanselmcollege":"saintanselmhawks.com","stbonaventureuniversity":"gobonnies.com","stcatherineuniversity":"stkatesathletics.com","stcloudstateuniversity":"stcloudstate.edu","stedwardsuniversity":"gohilltoppers.com","stjohnfisheruniversity":"sjfathletics.com","stjohnsuniversitynewyork":"redstormsports.com","saintjohnsuniversityminnesota":"gojohnnies.com","stjosephsuniversitynybrooklyn":"sjbkathletics.com","saintjosephsuniversity":"sjuhawks.com","stjosephsuniversitynewyorkli":"sjliathletics.com","stlawrenceuniversity":"saintsathletics.com","saintleouniversity":"saintleolions.com","saintlouisuniversity":"slubillikens.com","saintmartinsuniversity":"smusaints.com","saintmarysuniversityofminnesota":"saintmaryssports.com","stmarysuniversitytexas":"rattlerathletics.com","saintmaryscollegeofcalifornia":"smcgaels.com","saintmaryscollegeindiana":"belles.saintmarys.edu","stmaryscollegeofmaryland":"smcmathletics.com","saintmichaelscollege":"smcathletics.com","stnorbertcollege":"athletics.snc.edu","stolafcollege":"athletics.stolaf.edu","saintpetersuniversity":"saintpeterspeacocks.com","thecollegeofstscholastica":"csssaints.com","universityofstthomastexas":"ustcelts.com","stthomasaquinascollege":"stacathletics.com","universityofstthomasminnesota":"tommiesports.com","saintvincentcollege":"athletics.stvincent.edu","stanforduniversity":"gostanford.com","collegeofstatenisland":"csidolphins.com","stephenfaustinstateuniversity":"sfajacks.com","stetsonuniversity":"gohatters.com","stevensinstituteoftechnology":"stevensducks.com","stevensonuniversity":"gomustangsports.com","stocktonuniversity":"stocktonathletics.com","stonehillcollege":"stonehillskyhawks.com","stonybrookuniversity":"stonybrookathletics.com","suffolkuniversity":"gosuffolkrams.com","sulrossstateuniversity":"srlobos.com","stateuniversityofnewyorkatoldwestbury":"oldwestburypanthers.com","susquehannauniversity":"gosusqu.com","swarthmorecollege":"swarthmoreathletics.com","sweetbriarcollege":"vixenathletics.com","syracuseuniversity":"cuse.com","universityoftampa":"tampaspartans.com","tarletonstateuniversity":"tarletonsports.com","templeuniversity":"owlsports.com","tennesseestateuniversity":"tsutigers.com","tennesseetechnologicaluniversity":"ttusports.com","universityoftennesseeatchattanooga":"gomocs.com","universityoftennesseeknoxville":"utsports.com","universityoftennesseeatmartin":"utmsports.com","texasamuniversitycollegestation":"12thman.com","texasaminternationaluniversity":"godustdevils.com","texasamuniversitycorpuschristi":"goislanders.com","texasamuniversitykingsville":"javelinaathletics.com","universityoftexasatarlington":"utamavs.com","texaschristianuniversity":"gofrogs.com","texaslutheranuniversity":"tlubulldogs.com","theuniversityoftexasriograndevalley":"goutrgv.com","texassouthernuniversity":"tsusports.com","texasstateuniversity":"txstatebobcats.com","texastechuniversity":"texastech.com","texaswomansuniversity":"twuathletics.com","universityoftexasataustin":"texaslonghorns.com","universityoftexasatelpaso":"utepminers.com","universityoftexasatsanantonio":"goutsa.com","theuniversityoftexasattyler":"uttylerpatriots.com","thielcollege":"thielathletics.com","thomascollege":"thomasathletics.com","thomasjeffersonuniversity":"jeffersonrams.com","thomasmoreuniversity":"thomasmoresaints.com","tiffinuniversity":"gotiffindragons.com","universityoftoledo":"utrockets.com","towsonuniversity":"towsontigers.com","transylvaniauniversity":"transysports.com","treveccanazareneuniversity":"tnutrojans.com","trineuniversity":"trinethunder.com","trinitycollegeconnecticut":"bantamsports.com","trinityuniversitytexas":"trinitytigers.com","troyuniversity":"troytrojans.com","trumanstateuniversity":"trumanbulldogs.com","tuftsuniversity":"gotuftsjumbos.com","tulaneuniversity":"tulanegreenwave.com","theuniversityoftulsa":"tulsahurricane.com","tusculumuniversity":"tusculumpioneers.com","tuskegeeuniversity":"goldentigersports.com","usairforceacademy":"goairforcefalcons.com","uscoastguardacademy":"coastguardathletics.com","usmerchantmarineacademy":"usmmasports.com","usmilitaryacademy":"goarmywestpoint.com","usnavalacademy":"navysports.com","unioncollegenewyork":"unionathletics.com","unionuniversity":"uuathletics.com","upperiowauniversity":"uiupeacocks.com","ursinuscollege":"ursinusathletics.com","ursulinecollege":"ursulinearrows.com","theuniversityoftexaspermianbasin":"utpbfalcons.com","universityoftexasatdallas":"utdcomets.com","universityofutah":"utahutes.com","utahstateuniversity":"utahstateaggies.com","utahtechuniversity":"utahtechtrailblazers.com","utahvalleyuniversity":"gouvu.com","uticauniversity":"uticapioneers.com","valdostastateuniversity":"vstateblazers.com","valparaisouniversity":"valpoathletics.com","vanderbiltuniversity":"vucommodores.com","vanguarduniversity":"vanguardlions.com","vassarcollege":"vassarathletics.com","universityofvermont":"uvmathletics.com","vermontstateuniversitycastleton":"castletonsports.com","vermontstateuniversitylyndon":"lyndonhornets.com","vermontstateuniversityjohnson":"nvubadgers.com","villanovauniversity":"villanova.com","universityofvirginia":"virginiasports.com","theuniversityofvirginiascollegeatwise":"uvawisecavs.com","virginiacommonwealthuniversity":"vcuathletics.com","virginiamilitaryinstitute":"vmikeydets.com","virginiapolytechnicinstituteandstateuniversity":"hokiesports.com","virginiastateuniversity":"govsutrojans.com","virginiaunionuniversity":"vuusports.com","wabashcollege":"sports.wabash.edu","wagnercollege":"wagnerathletics.com","wakeforestuniversity":"godeacs.com","walshuniversity":"athletics.walsh.edu","warrenwilsoncollege":"warrenwilsonowls.com","wartburgcollege":"go-knights.net","washburnuniversity":"wusports.com","universityofwashington":"gohuskies.com","washingtonandleeuniversity":"generalssports.com","washingtonandjeffersoncollege":"gopresidents.com","washingtoncollegemaryland":"washingtoncollegesports.com","washingtonstateuniversity":"wsucougars.com","washingtonuniversityinstlouis":"washubears.com","waynestateuniversitymichigan":"wsuathletics.com","waynestatecollegenebraska":"wscwildcats.com","waynesburguniversity":"waynesburgsports.com","weberstateuniversity":"weberstatesports.com","websteruniversity":"websterathletics.com","wellesleycollege":"wellesleyblue.com","wentworthinstituteoftechnology":"wentworthathletics.com","wesleyanuniversityconnecticut":"wesleyan.edu","universityofwestalabama":"uwaathletics.com","westchesteruniversityofpennsylvania":"wcupagoldenrams.com","universityofwestflorida":"goargos.com","universityofwestgeorgia":"uwgathletics.com","westlibertyuniversity":"hilltoppersports.com","westtexasamuniversity":"gobuffsgo.com","westvirginiastateuniversity":"wvsuyellowjackets.com","westvirginiauniversity":"wvusports.com","westvirginiawesleyancollege":"wesleyanbobcats.com","westerncarolinauniversity":"catamountsports.com","westerncoloradouniversity":"gomountaineers.com","westernconnecticutstateuniversity":"westconnathletics.com","westernillinoisuniversity":"goleathernecks.com","westernkentuckyuniversity":"wkusports.com","westernmichiganuniversity":"wmubroncos.com","westernnewenglanduniversity":"wnegoldenbears.com","westernnewmexicouniversity":"wnmumustangs.com","westernoregonuniversity":"wouwolves.com","westernwashingtonuniversity":"wwuvikings.com","westfieldstateuniversity":"westfieldstateowls.com","westminstercollegemissouri":"wcbluejays.com","westminstercollegepennsylvania":"westminster.edu","westminsteruniversityutah":"westminstergriffins.com","westmontcollege":"athletics.westmont.edu","wheatoncollegeillinois":"athletics.wheaton.edu","wheatoncollegemassachusetts":"wheatoncollegelyons.com","wheelinguniversity":"wucardinals.com","whitmancollege":"whitman.edu","whittiercollege":"wcpoets.com","whitworthuniversity":"whitworthpirates.com","wichitastateuniversity":"goshockers.com","wideneruniversity":"widenerpride.com","wilkesuniversity":"gowilkesu.com","willametteuniversity":"willamette.prestosports.com","williammary":"tribeathletics.com","williamjewellcollege":"jewellcardinals.com","williampatersonuniversityofnewjersey":"wpupioneers.com","williampeaceuniversity":"gopeacepacers.com","williamscollege":"ephsports.williams.edu","wilmingtonuniversitydelaware":"athletics.wilmu.edu","wilmingtoncollegeohio":"wilmington.edu","wilsoncollege":"wilsonphoenix.com","wingateuniversity":"wingatebulldogs.com","winonastateuniversity":"winonastatewarriors.com","winstonsalemstateuniversity":"wssurams.com","winthropuniversity":"winthropeagles.com","wisconsinlutherancollege":"wlcsports.com","universityofwisconsineauclaire":"blugolds.com","universityofwisconsingreenbay":"greenbayphoenix.com","universityofwisconsinlacrosse":"uwlathletics.com","universityofwisconsinmadison":"uwbadgers.com","universityofwisconsinmilwaukee":"mkepanthers.com","universityofwisconsinoshkosh":"uwoshkoshtitans.com","universityofwisconsinparkside":"parksiderangers.com","universityofwisconsinplatteville":"letsgopioneers.com","universityofwisconsinriverfalls":"uwrfsports.com","universityofwisconsinstevenspoint":"athletics.uwsp.edu","universityofwisconsinstoutpolytechnic":"stoutbluedevils.com","universityofwisconsinsuperior":"uwsyellowjackets.com","universityofwisconsinwhitewater":"uwwsports.com","wittenberguniversity":"wittenbergtigers.com","woffordcollege":"wofford.edu","thecollegeofwooster":"woosterathletics.com","worcesterpolytechnicinstitute":"athletics.wpi.edu","worcesterstateuniversity":"wsulancers.com","wrightstateuniversity":"wsuraiders.com","universityofwyoming":"gowyo.com","xavieruniversity":"goxavier.com","yaleuniversity":"yalebulldogs.com","yeshivauniversity":"yumacs.com","yorkcollegepennsylvania":"ycpspartans.com","yorkcollegenewyork":"yorkathletics.com","youngharriscollege":"yhcathletics.com","youngstownstateuniversity":"ysusports.com"}''')

def presto_home(url):
    """PrestoSports also serves every school at <name>.prestosports.com, and
    that mirror often refuses servers. Find the school's own athletics domain
    (e.g. carnegiemellon -> athletics.cmu.edu) and use the same page there."""
    u = urllib.parse.urlparse(url)
    if not u.netloc.endswith(".prestosports.com"):
        return None
    sub = re.sub(r"[^a-z]", "", u.netloc.split(".")[0].lower())
    hits = {h for n, h in NCAA_HOSTS.items() if n.startswith(sub) or n.startswith("the" + sub) or n.startswith("universityof" + sub)}
    if len(hits) != 1:
        return None
    return urllib.parse.urlunparse(u._replace(netloc=hits.pop()))

def build_any(url):
    try:
        return _build_any(url)
    except Exception:
        alt = presto_home(url)
        if not alt:
            raise
        d = _build_any(alt)
        d["source"]["url"] = alt
        return d

def _build_any(url):
    kind, arg = route(url)
    if kind == "sidearm":
        d = build(arg)
    elif kind == "presto":
        d = build_presto(*arg)
    else:
        d = build_wmt(*arg)
    if d.get("photo"):
        d["photo"] = loadable_photo(d["photo"])
    d["div"] = division_for(url) or league_from_page(url)
    return d

# -------------------------------------------------------- HTTP handler ---
class handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        qs = urllib.parse.urlparse(self.path).query
        url = (urllib.parse.parse_qs(qs).get("url") or [""])[0].strip()
        if not url:
            return self._send(400, {"ok": False, "error": "Missing ?url= roster link"})
        try:
            route(url)
        except ValueError:
            if re.search(r"/sports/[a-z0-9-]+/roster/?$", urllib.parse.urlparse(url).path):
                return self._send(422, {"ok": False,
                    "error": "That's the whole team's roster page. Open the player on it and paste their own profile link."})
            return self._send(422, {"ok": False,
                "error": "That isn't a recognised roster profile link. Use the player's own page, "
                         "e.g. .../sports/mens-soccer/roster/name/00000 (Sidearm), "
                         ".../sports/wsoc/2025-26/bios/name (PrestoSports) or "
                         ".../roster/player/name (WMT)."})
        except Exception:
            pass
        try:
            return self._send(200, build_any(url))
        except Exception as e:
            return self._send(502, {"ok": False,
                "error": f"Could not read that roster page ({type(e).__name__}). "
                         "Check the link is the athlete's official roster page and try again."})
