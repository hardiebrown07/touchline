/* Demo backend.
 *
 * The production app talks to Supabase (Postgres + Auth) and two serverless
 * write endpoints. For the public demo there is no database: this file stands
 * in for the small part of the supabase-js client the app uses, plus the
 * /api/db and /api/calendly endpoints, so index.html runs unchanged.
 *
 * Data comes from demo/seed.json (public university and course data) and a
 * generator below (fictional athletes, prospects and calls, dated relative to
 * today so the demo never looks stale). Writes are kept in this browser's
 * localStorage, so each visitor gets their own copy. "Reset demo" clears it.
 */
(function () {
  const KEY = "touchline_demo_db_v2";
  const DAY = 86400e3;
  const now = Date.now();
  const iso = (t) => new Date(t).toISOString();
  const uuid = () =>
    "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 3) | 8).toString(16);
    });

  /* ---------- fictional people ---------- */
  // Deterministic, so every visitor sees the same starting data.
  let seed = 7;
  const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const pick = (a) => a[Math.floor(rnd() * a.length)];

  const COLLEGES = [
    ["Northfield State University", "NCAA D-I"], ["Carver College", "NCAA D-III"],
    ["Lakeshore University", "NCAA D-II"], ["Westbrook College", "NCAA D-III"],
    ["Pine Ridge State", "NCAA D-II"], ["Halden University", "NCAA D-I"],
    ["Marlow Community College", "NJCAA"], ["St. Bramwell University", "NCAA D-III"],
  ];
  const CONFERENCES = ["Northern Lakes", "Old Colony", "Great Divide", "Tri-Rivers"];
  const FIRST_W = ["Ava", "Maddie", "Chloe", "Nina", "Erin", "Tess", "Lena", "Jordan", "Riley", "Sophie"];
  const FIRST_M = ["Luca", "Owen", "Mateo", "Caleb", "Finn", "Marcus", "Theo", "Ethan", "Kai", "Noah"];
  const LAST = ["Hartley", "Moreno", "Fitzgerald", "Okafor", "Lindqvist", "Delaney", "Brennan", "Castellano",
    "Whitaker", "Nakamura", "Petrov", "Sullivan", "Achebe", "Romero", "Kowalski", "Ferreira", "Gallagher",
    "Holloway", "Ivanova", "Jensen", "Keane", "Larkin", "Mbeki", "Navarro", "Oduya", "Prescott", "Quinlan",
    "Rourke", "Sandoval", "Thorne", "Underwood", "Vance", "Wexford", "Yardley", "Zielinski", "Abernathy",
    "Blackwood", "Calloway", "Dunmore", "Ellery"];
  const POS = [["Forward", "FW"], ["Midfielder", "MF"], ["Defender", "DF"], ["Goalkeeper", "GK"]];
  const STAFF = ["Maya", "Tom", "Priya"];

  function athletes() {
    const out = [];
    for (let i = 0; i < 14; i++) {
      const w = i % 2 === 0;
      const [school, div] = COLLEGES[i % COLLEGES.length];
      const [pos, line] = POS[i % 4];
      const name = `${(w ? FIRST_W : FIRST_M)[i % 10]} ${LAST[i]}`;
      const between = (lo, hi) => lo + Math.floor(rnd() * (hi - lo + 1));
      const pct = (n, d) => (d ? (n / d).toFixed(3).replace(/^0/, "") : ".000");
      const rate = { FW: [4, 13, 1, 7], MF: [1, 6, 2, 9], DF: [0, 2, 0, 4], GK: [0, 0, 0, 0] }[line];
      const seasons = [2026, 2025, 2024, 2023].map((y, k) => {
        const sgp = between(14, 21), gs = Math.max(0, sgp - between(0, k === 3 ? 10 : 4));
        const sg = between(rate[0], rate[1]), sa = between(rate[2], rate[3]);
        const sog = sg + between(3, 12), sh = sog + between(6, 24);
        const min = gs * between(74, 88) + (sgp - gs) * between(15, 35);
        return [String(y), sgp, gs, sg, sa, sg * 2 + sa, sh, pct(sg, sh), sog, pct(sog, sh), String(Math.min(sg, between(0, 4))), "0-0", min];
      });
      const sum = (c) => seasons.reduce((t, r) => t + Number(r[c]), 0);
      const gp = sum(1), g = sum(3), a = sum(4), mins = sum(12);
      const total = ["Career", gp, sum(2), g, a, sum(5), sum(6), pct(g, sum(6)), sum(8), pct(sum(8), sum(6)), String(sum(10)), "0-0", mins.toLocaleString("en-US")];
      seasons.forEach((r) => { r[12] = r[12].toLocaleString("en-US"); });
      out.push({
        id: uuid(), name, sport: w ? "wsoc" : "msoc", position: pos, jersey: String(2 + i), school, team: null,
        division: div, conference: CONFERENCES[i % CONFERENCES.length], height: `5-${6 + (i % 6)}`, hometown: pick(["Portland, OR", "Austin, TX", "Columbus, OH", "Denver, CO", "Raleigh, NC", "Madison, WI"]),
        major: pick(["Business", "Kinesiology", "Psychology", "Biology", "Economics", "Sport Management"]),
        gpa: Math.round((3 + rnd() * 0.9) * 10) / 10, grad_year: 2027, seeking_level: pick(["Postgraduate", "Undergraduate"]),
        seeking_region: "Scotland", photo_url: null, status: i % 5 === 4 ? "pending" : "verified",
        stats: {
          strip: line === "GK"
            ? [[String(gp), "GP"], [String(150 + Math.floor(rnd() * 80)), "Saves"], [".78" + (i % 9), "SV%"], [String(8 + i % 9), "Shutouts"], ["1.1" + (i % 9), "GAA"]]
            : [[String(gp), "GP"], [String(g), "Goals"], [String(a), "Assists"], [String(g * 2 + a), "Points"], [mins.toLocaleString("en-US"), "Min"]],
          career: line === "GK" ? [] : seasons, tot: line === "GK" ? null : total, highs: null,
          schools: [{ school, team: "", from: 2023, to: 2026, seasons: 4, url: "" }],
        },
        created_at: iso(now - (40 - i * 2) * DAY), updated_at: iso(now - i * DAY),
      });
    }
    return out;
  }

  const REASONS = ["Watchlist", "Watchlist", "D1 transfer", "Pro route", "Went silent", "Finances", "Finances", "Academics", "Not a fit", "Signed elsewhere"];
  const STATUS = {
    intro: ["Intro call booked", "Positive intro call", "Intro complete, keen on Scotland"],
    newintake: ["Needs second call booking", "Brochure sent, awaiting reply"],
    second: ["Second call complete", "Good second call, parents interested"],
    parent: ["Parent call booked", "Parent call done, discussing costs"],
    board: ["In internal review"],
    contract: ["Contract sent", "Reviewing contract with family"],
  };
  const NEXT = ["Book second call", "Send programme shortlist", "Follow up on WhatsApp", "Chase parent call", "Send contract", "Check eligibility remaining"];

  function pipeline(aths) {
    const prospects = [], acts = [], meets = [];
    const stages = ["intro", "intro", "newintake", "newintake", "newintake", "second", "second", "parent", "board", "contract", "contract"];
    for (let i = 0; i < 40; i++) {
      const w = i % 2 === 1;
      const linked = i < aths.length ? aths[i] : null;
      const name = linked ? linked.name : `${(w ? FIRST_W : FIRST_M)[(i * 3) % 10]} ${LAST[(i + 14) % LAST.length]}`;
      const outcome = i < 22 ? "active" : i < 30 ? "longterm" : i < 38 ? "closed" : "client";
      const stage = outcome === "active" ? stages[i % stages.length] : null;
      const created = now - (90 - i * 2) * DAY;
      const updated = now - ((i * 5) % 26) * DAY - 3600e3 * (i % 7);
      const id = uuid();
      prospects.push({
        id, athlete_id: linked ? linked.id : null, name, email: null, phone: null,
        school: linked ? null : pick(COLLEGES)[0], current_year: pick(["Junior", "Senior", "Grad Student"]),
        parent_name: null, parent_email: null, parent_phone: null, source: pick(["Instagram", "Referral", "Calendly", "Combine"]),
        intake: pick(["2026", "2027", "2027"]), pathway: "", stage, owner: STAFF[i % 3],
        status: stage ? pick(STATUS[stage]) : outcome === "client" ? "Signed, onboarding" : "Moved off the board",
        next_action: outcome === "active" ? pick(NEXT) : null,
        due: outcome === "active" && i % 3 !== 0 ? new Date(now + ((i % 9) - 3) * DAY).toISOString().slice(0, 10) : null,
        waiting: pick(["us", "athlete", "parent"]), outcome, notes: null,
        reason: outcome === "longterm" || outcome === "closed" ? REASONS[i % REASONS.length] : null,
        revisit_on: outcome === "longterm" && i % 2 === 0 ? new Date(now + ((i % 5) - 2) * 7 * DAY).toISOString().slice(0, 10) : null,
        archived_at: null, created_at: iso(created), updated_at: iso(updated),
      });
      acts.push({ id: uuid(), prospect_id: id, body: "Added to the pipeline", icon: "user", created_at: iso(created) });
      if (stage && stage !== "intro") acts.push({ id: uuid(), prospect_id: id, body: "Moved to <b>" + stage.replace("newintake", "second call to book") + "</b>", icon: "flag", created_at: iso(updated) });
      if (i % 4 === 0 && outcome === "active") {
        const t = now + (1 + (i % 6)) * DAY + 14 * 3600e3;
        meets.push({ id: uuid(), prospect_id: id, kind: pick(["Discovery Call", "Second Call", "Parent Call"]), starts_at: iso(t), ends_at: iso(t + 1800e3),
          status: "scheduled", host: STAFF[i % 3], join_url: null, summary: null, calendly_invitee_uri: "demo-" + id, calendly_event_uri: "demo-ev-" + id, calendly_updated_at: iso(now) });
        acts.push({ id: uuid(), prospect_id: id, body: "Calendly: <b>Discovery Call</b> booked", icon: "mail", created_at: iso(now - 2 * DAY) });
      }
    }
    return { prospects, acts, meets };
  }

  function stagesSeed() {
    return [["intro", "Intro / Early Follow-Up"], ["newintake", "Second Call to Book"], ["second", "Second / Next-Stage Call"],
      ["parent", "Parent Call / Advanced Follow-Up"], ["board", "Internal Review"], ["contract", "Contract / Decision"]]
      .map(([id, name], position) => ({ id, name, position, created_at: iso(now - 120 * DAY) }));
  }

  /* ---------- database ---------- */
  let DB = null, loading = null;
  // Several queries run at boot. They must share one load, or each would
  // generate its own athletes and the prospect links would not match.
  const load = () => (DB ? Promise.resolve(DB) : (loading = loading || build()));
  async function build() {
    try { const s = JSON.parse(localStorage.getItem(KEY) || "null"); if (s && s.universities) return (DB = s); } catch (e) {}
    const base = await fetch("demo/seed.json").then((r) => r.json());
    const aths = athletes(), p = pipeline(aths);
    const c = { total: 34, active: 18, signed: 1, contract: 2, board: 1, parent: 2, newintake: 6, longterm: 7 };
    DB = {
      universities: base.universities, courses: base.courses, sports_programmes: base.sports_programmes || [],
      athletes: aths, rosters: [], media: [], pipeline_stages: stagesSeed(),
      prospects: p.prospects, prospect_activities: p.acts, prospect_meetings: p.meets,
      pipeline_snapshots: [{ taken_on: new Date(now - 7 * DAY).toISOString().slice(0, 10), counts: c, source: "Demo data", created_at: iso(now - 7 * DAY) }],
      integration_state: [], profiles: [{ id: "demo-staff", role: "admin", full_name: "Demo Staff", email: "demo@touchline.example" }],
    };
    persist();
    return DB;
  }
  function persist() { try { localStorage.setItem(KEY, JSON.stringify(DB)); } catch (e) {} }
  window.resetDemoData = function () { try { localStorage.removeItem(KEY); } catch (e) {} location.reload(); };

  const PK = { universities: "id", pipeline_stages: "id", integration_state: "key", pipeline_snapshots: "taken_on", rosters: "url" };
  const pkOf = (t) => PK[t] || "id";

  /* ---------- query builder (the subset index.html uses) ---------- */
  function Query(table) {
    this.t = table; this.op = "select"; this.f = []; this.ord = null; this.rng = null; this.one = false; this.payload = null; this.conflict = null;
  }
  const P = Query.prototype;
  P.select = function () { if (this.op === "select" || !this.op) this.op = "select"; return this; };
  P.eq = function (c, v) { this.f.push((r) => String(r[c]) === String(v)); return this; };
  P.in = function (c, vs) { const s = new Set(vs.map(String)); this.f.push((r) => s.has(String(r[c]))); return this; };
  P.order = function (c, o) { this.ord = [c, !(o && o.ascending === false)]; return this; };
  P.range = function (a, b) { this.rng = [a, b]; return this; };
  P.limit = function (n) { this.rng = [0, n - 1]; return this; };
  P.maybeSingle = function () { this.one = true; return this; };
  P.single = P.maybeSingle;
  P.insert = function (rows) { this.op = "insert"; this.payload = [].concat(rows); return this; };
  P.upsert = function (rows, o) { this.op = "upsert"; this.payload = [].concat(rows); this.conflict = o && o.onConflict; return this; };
  P.update = function (vals) { this.op = "update"; this.payload = vals; return this; };
  P.delete = function () { this.op = "delete"; return this; };
  P.then = function (res, rej) { return this.run().then(res, rej); };
  P.run = async function () {
    const db = await load(); const rows = (db[this.t] = db[this.t] || []);
    const match = (r) => this.f.every((fn) => fn(r));
    let data = null;
    if (this.op === "select") {
      data = rows.filter(match);
      if (this.ord) { const [c, asc] = this.ord; data = [...data].sort((a, b) => ((a[c] ?? "") > (b[c] ?? "") ? 1 : (a[c] ?? "") < (b[c] ?? "") ? -1 : 0) * (asc ? 1 : -1)); }
      if (this.rng) data = data.slice(this.rng[0], this.rng[1] + 1);
      data = JSON.parse(JSON.stringify(data));
    } else if (this.op === "insert" || this.op === "upsert") {
      const key = this.conflict || pkOf(this.t);
      data = this.payload.map((r) => {
        const i = this.op === "upsert" ? rows.findIndex((x) => r[key] != null && String(x[key]) === String(r[key])) : -1;
        if (i >= 0) { rows[i] = { ...rows[i], ...r }; return rows[i]; }
        const nr = { ...(pkOf(this.t) === "id" && !r.id ? { id: uuid() } : {}), created_at: iso(Date.now()), ...r };
        rows.push(nr); return nr;
      });
      persist();
    } else if (this.op === "update") {
      data = rows.filter(match); data.forEach((r) => Object.assign(r, this.payload)); persist();
    } else if (this.op === "delete") {
      const keep = rows.filter((r) => !match(r)); data = rows.filter(match); db[this.t] = keep; persist();
    }
    if (this.one) data = data && data.length ? data[0] : null;
    return { data, error: null };
  };

  /* ---------- auth ---------- */
  const SKEY = "touchline_demo_session";
  const listeners = [];
  const session = () => { try { return JSON.parse(localStorage.getItem(SKEY) || "null"); } catch (e) { return null; } };
  const emit = (ev, s) => listeners.forEach((fn) => { try { fn(ev, s); } catch (e) {} });
  const auth = {
    async getSession() { return { data: { session: session() }, error: null }; },
    async getUser() { const s = session(); return { data: { user: s && s.user }, error: null }; },
    async signInWithPassword({ email }) {
      // Any address works in the demo; the account is always a staff account.
      const s = { access_token: "demo", user: { id: "demo-staff", email: email || "demo@touchline.example" } };
      try { localStorage.setItem(SKEY, JSON.stringify(s)); } catch (e) {}
      emit("SIGNED_IN", s); return { data: { session: s, user: s.user }, error: null };
    },
    async signOut() { try { localStorage.removeItem(SKEY); } catch (e) {} emit("SIGNED_OUT", null); return { error: null }; },
    async updateUser() { return { data: {}, error: null }; },
    async refreshSession() { return { data: { session: session() }, error: null }; },
    async resetPasswordForEmail() { return { data: {}, error: null }; },
    onAuthStateChange(fn) { listeners.push(fn); return { data: { subscription: { unsubscribe() {} } } }; },
  };

  const client = { from: (t) => new Query(t), auth };
  window.supabase = { createClient: () => client };
  window.DEMO = true;

  /* ---------- the two write endpoints ---------- */
  const realFetch = window.fetch.bind(window);
  const json = (o) => new Response(JSON.stringify(o), { status: 200, headers: { "Content-Type": "application/json" } });
  window.fetch = async function (u, opts) {
    const url = typeof u === "string" ? u : u.url;
    if (url.startsWith("/api/db")) {
      const b = JSON.parse((opts && opts.body) || "{}"), q = new Query(b.table);
      if (b.action === "delete") { Object.entries(b.match || {}).forEach(([k, v]) => q.eq(k, v)); return json({ ok: true, data: (await q.delete().run()).data }); }
      const rows = b.rows || (b.row ? [b.row] : []);
      const conflict = { universities: "id", rosters: "url", sports_programmes: "university_id,key" }[b.table];
      const r = conflict && conflict.includes(",")
        ? { data: rows } : await q.upsert(rows, { onConflict: conflict }).run();
      return json({ ok: true, data: r.data });
    }
    if (url.startsWith("/api/calendly")) {
      return json({ ok: true, events: 0, checked: 0, matched: 0, created: 0, meetings: 0, fields_filled: 0, skipped_unknown: 0, demo: true });
    }
    return realFetch(u, opts);
  };
})();
