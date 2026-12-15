"""The team database: saved AI Ark searches, exported people (so nobody pays twice), which lead went to which
client/campaign, and the lead-search reviews.

DATABASE_URL set (Postgres, e.g. Neon on Vercel): every CSM shares it.
Not set: SQLite at GTM_DB_PATH (default .data/gtm.db). On Vercel that file lives in /tmp and is lost between
requests, so status() says so and the page shows a warning.
"""
import json, os, re, sqlite3, threading, time, uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEARCH_TTL = 7 * 86400      # a saved search page is reused for 7 days
PERSON_TTL = 90 * 86400     # an exported person (email) is reused for 90 days; people change jobs

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS searches (
        id TEXT PRIMARY KEY, client TEXT, campaign TEXT, created_by TEXT, status TEXT,
        spec TEXT, inapp TEXT, api_body TEXT, api_only TEXT, total INTEGER, n INTEGER, note TEXT,
        reviewer TEXT, review_note TEXT, events TEXT, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS search_pages (
        key TEXT PRIMARY KEY, total INTEGER, rows TEXT, fetched_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS people (
        aiark_id TEXT PRIMARY KEY, email TEXT, email_status TEXT, domain TEXT, data TEXT, exported_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS lead_use (
        aiark_id TEXT, client TEXT, campaign TEXT, search_id TEXT, used_at DOUBLE PRECISION,
        PRIMARY KEY (aiark_id, client, campaign))""",
    """CREATE TABLE IF NOT EXISTS docs (
        path TEXT PRIMARY KEY, data TEXT, updated_by TEXT, updated_at DOUBLE PRECISION)""",
    # background jobs (lib/jobs.py): a big list build, per-lead emails, a Smartlead setup
    """CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, kind TEXT, search_id TEXT, client TEXT, status TEXT, stage TEXT, state TEXT,
        created_by TEXT, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION, lock_until DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS job_rows (
        job_id TEXT, idx INTEGER, stage TEXT, next_at DOUBLE PRECISION, data TEXT, PRIMARY KEY (job_id, idx))""",
    # waterfall caches: nobody pays twice to find or verify the same person or email (90 days)
    """CREATE TABLE IF NOT EXISTS email_find (key TEXT PRIMARY KEY, email TEXT, source TEXT, at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS email_verify (email TEXT PRIMARY KEY, data TEXT, at DOUBLE PRECISION)""",
]
_lock = threading.Lock()
_conn = None


def _pg():
    return bool(os.environ.get("DATABASE_URL"))


def status():
    if _pg():
        return {"kind": "postgres", "shared": True}
    return {"kind": "sqlite", "shared": not os.environ.get("VERCEL"), "path": str(_sqlite_path())}


def _sqlite_path():
    if os.environ.get("GTM_DB_PATH"):
        return Path(os.environ["GTM_DB_PATH"])
    return Path("/tmp/gtm.db") if os.environ.get("VERCEL") else ROOT / ".data" / "gtm.db"


def connect():
    global _conn
    if _conn is not None and getattr(_conn, "closed", False):  # psycopg: Neon closed it while the function slept
        _conn = None
    if _conn is None:
        if _pg():
            import psycopg
            # prepare_threshold=None: no server-side prepared statements, so Neon's pooled (PgBouncer) URL works
            c = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, prepare_threshold=None)
        else:
            p = _sqlite_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(p), check_same_thread=False, isolation_level=None)
        with _lock:
            for s in SCHEMA:
                c.execute(s)
        _conn = c
    return _conn


def _dropped(e):
    """A connection that is gone (Neon closes idle ones; a closed SQLite handle in tests), not a bad query."""
    if isinstance(e, sqlite3.ProgrammingError) and "closed" in str(e).lower():
        return True
    if _pg():
        import psycopg
        return isinstance(e, (psycopg.OperationalError, psycopg.InterfaceError))
    return False


def _run(fn):
    """fn(conn) under the lock. When the connection was dropped, open a new one and run it once more: every write here
    is an upsert, ON CONFLICT DO NOTHING or a conditional UPDATE, so running one twice is safe."""
    global _conn
    for attempt in (0, 1):
        c = connect()
        try:
            with _lock:
                return fn(c)
        except Exception as e:  # noqa: BLE001
            if attempt or not _dropped(e):
                raise
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
            _conn = None


def reset(path=None):
    """Tests: point at a fresh SQLite file."""
    global _conn
    if _conn is not None:
        _conn.close()
    _conn = None
    if path:
        os.environ["GTM_DB_PATH"] = str(path)


def _exec(sql, params=()):
    if _pg():
        sql = sql.replace("?", "%s")

    def go(c):
        cur = c.execute(sql, params)
        try:
            rows = cur.fetchall()
        except Exception:  # noqa: BLE001 - statements without rows
            rows = []
        return rows, [d[0] for d in (cur.description or [])]
    rows, cols = _run(go)
    return [dict(zip(cols, r)) for r in rows]


def q(sql, params=()):
    connect()
    return _exec(sql, params)


def upsert(table, key_cols, row):
    connect()
    cols = list(row)
    upd = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in key_cols) or f"{key_cols[0]}=excluded.{key_cols[0]}"
    sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
           f"ON CONFLICT ({', '.join(key_cols)}) DO UPDATE SET {upd}")
    _exec(sql, tuple(row[c] for c in cols))


# ---------- searches (reviews) ----------

JSON_COLS = ("spec", "inapp", "api_body", "api_only", "events")


def _row(r):
    if not r:
        return None
    r = dict(r)
    for k in JSON_COLS:
        if r.get(k) is not None:
            r[k] = json.loads(r[k])
    return r


def save_search(s):
    s = dict(s)
    s.setdefault("id", "s_" + uuid.uuid4().hex[:10])
    s.setdefault("created_at", time.time())
    s["updated_at"] = time.time()
    upsert("searches", ["id"], {k: (json.dumps(v) if k in JSON_COLS and v is not None else v) for k, v in s.items()})
    return get_search(s["id"])


def get_search(sid):
    rows = q("SELECT * FROM searches WHERE id=?", (sid,))
    return _row(rows[0]) if rows else None


def list_searches(client=None, status=None, limit=50):
    sql, p = "SELECT * FROM searches WHERE 1=1", []
    if client:
        sql += " AND lower(client)=lower(?)"; p.append(client)
    if status:
        sql += " AND status=?"; p.append(status)
    sql += " ORDER BY updated_at DESC LIMIT ?"; p.append(int(limit))
    return [_row(r) for r in q(sql, tuple(p))]


# ---------- AI Ark cache ----------

def get_page(key, ttl=SEARCH_TTL):
    rows = q("SELECT * FROM search_pages WHERE key=?", (key,))
    if rows and time.time() - rows[0]["fetched_at"] < ttl:
        return {"total": rows[0]["total"], "rows": json.loads(rows[0]["rows"]), "fetched_at": rows[0]["fetched_at"]}
    return None


def put_page(key, total, rows):
    upsert("search_pages", ["key"], {"key": key, "total": total, "rows": json.dumps(rows), "fetched_at": time.time()})


def get_people(ids, ttl=PERSON_TTL):
    if not ids:
        return {}
    rows = q(f"SELECT * FROM people WHERE aiark_id IN ({', '.join('?' for _ in ids)})", tuple(ids))
    now = time.time()
    return {r["aiark_id"]: {**json.loads(r["data"]), "_exported_at": r["exported_at"]}
            for r in rows if now - r["exported_at"] < ttl}


def put_person(aiark_id, person):
    upsert("people", ["aiark_id"], {"aiark_id": aiark_id, "email": person.get("email"), "email_status": person.get("email_status"),
                                    "domain": person.get("domain"), "data": json.dumps(person), "exported_at": time.time()})


def put_people(people):
    """Many put_person calls in one round trip (an export saves hundreds at a time)."""
    rows = [(p["aiark_id"], p.get("email"), p.get("email_status"), p.get("domain"), json.dumps(p), time.time()) for p in people if p.get("aiark_id")]
    if not rows:
        return
    connect()
    _many("INSERT INTO people (aiark_id, email, email_status, domain, data, exported_at) VALUES (?, ?, ?, ?, ?, ?) "
          "ON CONFLICT (aiark_id) DO UPDATE SET email=excluded.email, email_status=excluded.email_status, domain=excluded.domain, "
          "data=excluded.data, exported_at=excluded.exported_at", rows)


def used_ids(client, ids=None):
    """aiark_ids already given to this client (any campaign), so one client never emails a person twice."""
    rows = q("SELECT aiark_id, campaign FROM lead_use WHERE lower(client)=lower(?)", (client,))
    out = {r["aiark_id"]: r["campaign"] for r in rows}
    return {i: out[i] for i in ids if i in out} if ids is not None else out


def used_domains(client):
    """Company domains this client already got leads from (any campaign): an expansion skips them."""
    rows = q("SELECT DISTINCT p.domain FROM lead_use u JOIN people p ON p.aiark_id=u.aiark_id "
             "WHERE lower(u.client)=lower(?) AND p.domain IS NOT NULL AND p.domain<>''", (client,))
    return {r["domain"].lower() for r in rows}


def mark_used(aiark_id, client, campaign, search_id):
    upsert("lead_use", ["aiark_id", "client", "campaign"],
           {"aiark_id": aiark_id, "client": client, "campaign": campaign or "", "search_id": search_id, "used_at": time.time()})


def search_leads(search_id):
    """The people a pulled search gave its client, in the order they were saved."""
    rows = q("SELECT aiark_id FROM lead_use WHERE search_id=? ORDER BY used_at", (search_id,))
    ppl = get_people([r["aiark_id"] for r in rows], ttl=10 ** 10)
    return [{k: v for k, v in ppl[r["aiark_id"]].items() if not k.startswith("_")} for r in rows if r["aiark_id"] in ppl]


# ---------- background jobs ----------

def save_job(j):
    j = dict(j)
    j.setdefault("id", "j_" + uuid.uuid4().hex[:10])
    j.setdefault("created_at", time.time())
    j["updated_at"] = time.time()
    row = {k: j.get(k) for k in ("id", "kind", "search_id", "client", "status", "stage", "created_by", "created_at", "updated_at")}
    row["state"] = json.dumps(j.get("state") or {})
    upsert("jobs", ["id"], row)
    return get_job(j["id"])


def get_job(jid):
    rows = q("SELECT * FROM jobs WHERE id=?", (jid,))
    if not rows:
        return None
    r = dict(rows[0])
    r["state"] = json.loads(r["state"] or "{}")
    return r


def checkpoint(job):
    """Save a job in the middle of a step, right after something that can't be undone or paid for again (a Smartlead
    campaign created, an AI Ark export started, a page of results bought). A step cut off by the function's time limit
    never reaches jobs.step's final save, so without this the next step would do it all again."""
    if job.get("id"):
        save_job(job)


def list_jobs(search_id=None, kind=None, status=None, limit=50, oldest_first=False):
    sql, p = "SELECT * FROM jobs WHERE 1=1", []
    for col, v in (("search_id", search_id), ("kind", kind), ("status", status)):
        if v:
            sql += f" AND {col}=?"; p.append(v)
    sql += " ORDER BY updated_at ASC LIMIT ?" if oldest_first else " ORDER BY created_at DESC LIMIT ?"
    p.append(int(limit))
    out = []
    for r in q(sql, tuple(p)):
        r = dict(r); r["state"] = json.loads(r["state"] or "{}"); out.append(r)
    return out


def lock_job(jid, seconds):
    """Take the job for one step. False when another step (a second tab, the cron) holds it."""
    now = time.time()
    sql = "UPDATE jobs SET lock_until=? WHERE id=? AND (lock_until IS NULL OR lock_until<?)"
    if _pg():
        sql = sql.replace("?", "%s")
    return _run(lambda c: (c.execute(sql, (now + seconds, jid, now)).rowcount or 0) > 0)


def unlock_job(jid):
    q("UPDATE jobs SET lock_until=NULL WHERE id=?", (jid,))


def _many(sql, vals):
    if _pg():
        sql = sql.replace("?", "%s")

    def go(c):
        if _pg():
            with c.cursor() as cur:
                cur.executemany(sql, vals)
        else:
            c.executemany(sql, vals)
    _run(go)


def add_rows(job_id, rows, start, stage):
    sql = "INSERT INTO job_rows (job_id, idx, stage, next_at, data) VALUES (?, ?, ?, ?, ?) ON CONFLICT (job_id, idx) DO NOTHING"
    _many(sql, [(job_id, start + i, stage, 0, json.dumps(r)) for i, r in enumerate(rows)])


def get_rows(job_id, stages=None, limit=None, due=False):
    sql, p = "SELECT idx, stage, next_at, data FROM job_rows WHERE job_id=?", [job_id]
    if stages:
        sql += f" AND stage IN ({', '.join('?' for _ in stages)})"; p += list(stages)
    if due:
        sql += " AND (next_at IS NULL OR next_at<=?)"; p.append(time.time())
    sql += " ORDER BY idx"
    if limit:
        sql += " LIMIT ?"; p.append(int(limit))
    return [{"idx": r["idx"], "stage": r["stage"], "next_at": r["next_at"], **json.loads(r["data"])} for r in q(sql, tuple(p))]


def set_rows(job_id, rows):
    """rows: [{"idx", "stage", "next_at"?, ...data}] -> one batch of updates."""
    if not rows:
        return
    vals = []
    for r in rows:
        d = {k: v for k, v in r.items() if k not in ("idx", "stage", "next_at")}
        vals.append((r["stage"], r.get("next_at") or 0, json.dumps(d), job_id, r["idx"]))
    _many("UPDATE job_rows SET stage=?, next_at=?, data=? WHERE job_id=? AND idx=?", vals)


def row_counts(job_id):
    return {r["stage"]: r["n"] for r in q("SELECT stage, COUNT(*) AS n FROM job_rows WHERE job_id=? GROUP BY stage", (job_id,))}


def find_cache_get(key, ttl=PERSON_TTL):
    rows = q("SELECT * FROM email_find WHERE key=?", (key,))
    return rows[0] if rows and time.time() - rows[0]["at"] < ttl else None


def find_cache_put(key, email, source):
    upsert("email_find", ["key"], {"key": key, "email": email, "source": source, "at": time.time()})


def verify_cache_get(email, ttl=PERSON_TTL):
    rows = q("SELECT * FROM email_verify WHERE email=?", (email,))
    return json.loads(rows[0]["data"]) if rows and time.time() - rows[0]["at"] < ttl else None


def verify_cache_put(email, data):
    upsert("email_verify", ["email"], {"email": email, "data": json.dumps(data), "at": time.time()})


# ---------- documents (Copy Studio saves one per client) ----------

def studio_slug(s):
    """The same slug Copy Studio uses (public/copy.html: slug)."""
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80] or "untitled"


def studio_doc(client, *campaigns):
    """Copy Studio's saved copy for one of a client's campaigns (studios/<client>--<campaign>, the first name that has
    copy), else the client's untitled copy from before campaigns had names (studios/<client>)."""
    for c in campaigns:
        if c and str(c).strip():
            d = get_doc(f"studios/{studio_slug(client)[:40]}--{studio_slug(c)[:37]}")
            if d:
                return d
    return get_doc("studios/" + studio_slug(client))


def campaign_of_search(search_id):
    """The campaign name of the session that uses this lead search, else the search's own name."""
    for r in q("SELECT path FROM docs WHERE path LIKE ? ORDER BY updated_at DESC LIMIT 300", ("sessions/%",)):
        d = (get_doc(r["path"]) or {}).get("data") or {}
        if d.get("search_id") == search_id and (d.get("campaign") or "").strip():
            return d["campaign"]
    return ((get_search(search_id) or {}).get("campaign") or "") if search_id else ""


def get_doc(path):
    rows = q("SELECT * FROM docs WHERE path=?", (path,))
    return {"data": json.loads(rows[0]["data"]), "updated_by": rows[0]["updated_by"], "updated_at": rows[0]["updated_at"]} if rows else None


def set_doc(path, data, who=""):
    upsert("docs", ["path"], {"path": path, "data": json.dumps(data), "updated_by": who, "updated_at": time.time()})


def delete_doc(path):
    q("DELETE FROM docs WHERE path=?", (path,))
