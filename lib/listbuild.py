"""The full lead list for an approved search, as a background job (lib/jobs.py runs it in short steps).

  export      AI Ark bulk export (up to 10,000 per export, ~1 credit per contact), polled until DONE. A bigger list
              (up to 50,000) is cut by company headcount into parts of 10,000 or fewer, exported one after another
  download    every contact saved to the job (and to the team database, so nobody pays for them again)
  dedupe      emails already in the client's Smartlead campaigns, and people the team already gave this client
  clean       duplicates, already contacted, held gateways (Proofpoint, Mimecast, IronPort), off-target titles/industries
  waterfall   find missing emails: LeadMagic, then Icypeas; verify: MillionVerifier, then BounceBan for catch-all/unknown
  done        deliverable leads, a drop table and the spend per tool

Same rules as cymate-gtm stages/2-lead-list (aiark_pull.py, smartlead_export.py, clean.py, email_waterfall.py).
Every step is short and saved, so a closed tab, a timeout or a crash never pays twice. Find and verify results are
cached for 90 days in the team database.
"""
import csv, io, json, re, time, urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import store

ARK = "https://api.ai-ark.com/api/developer-portal/v1"
SL = "https://server.smartlead.ai/api/v1"
EXPORT_LIMIT = 10000
YIELD = 0.4             # share of pulled contacts that end up deliverable (35 to 45%)
WATERFALL_BATCH, WORKERS = 48, 8
SKIP_CAMPAIGNS = ("subsequence", "no show")
GATEWAY_PATTERNS = {
    "proofpoint": (["pphosted", "ppe-hosted", "proofpoint"], ["proofpoint"]),
    "mimecast": (["mimecast"], ["mimecast"]),
    "ironport": (["iphmx", "ironport"], ["cisco ironport", "ironport"]),
}
WAITING = ("find", "icy_wait", "verify", "bb_wait")


class JobError(Exception):
    pass


# ---------- outside calls (replaceable in tests) ----------

def _common():
    import common
    return common


def http(method, url, body=None, headers=None, timeout=90):
    return _common().http(method, url, body, headers, timeout=timeout)


def key(name):
    try:
        return _common().tool_key(name)
    except SystemExit as e:
        raise JobError(f"{name} key missing in Airtable: {e}")


def smartlead_key(client):
    try:
        return _common().smartlead_key(client)
    except SystemExit as e:
        raise JobError(str(e))


def webhook():
    try:
        return _common().optional_tool_key("aiark_webhook")
    except SystemExit:
        return None


# ---------- big lists: one search cut into exports of 10,000 or fewer ----------
# AI Ark exports at most 10,000 contacts at a time. A bigger list is cut by company headcount into ranges that don't
# overlap (AI Ark's own size bands first, then halves of a band that's still too big), each range is counted (one person returned, 0.5 credit),
# and the job exports them one after another into the same list. The cleaning step dedupes across them by AI Ark id.

MAX_LIST = 50000        # one job; more than this is a mistake more often than a plan
MAX_SLICES = 30
MAX_PARTS = 80          # a search over many companies: groups of 300 companies, one export each
SIZE_BANDS = [(1, 10), (11, 20), (21, 50), (51, 100), (101, 200), (201, 500), (501, 1000), (1001, 2000), (2001, 5000),
              (5001, 10000), (10001, None)]


def count(body):
    """How many people a search finds: asks for one person, so it costs 0.5 AI Ark credit."""
    code, js = http("POST", f"{ARK}/people", {**body, "page": 0, "size": 1}, {"X-TOKEN": key("aiark")})
    if code != 200 or not isinstance(js, dict):
        raise JobError(f"AI Ark count error {code}: {str(js)[:300]}")
    return int(js.get("totalElements") or 0)


def with_size(body, lo, hi):
    b = json.loads(json.dumps(body))
    rng = {"start": lo}
    if hi is not None:
        rng["end"] = hi
    b.setdefault("account", {})["employeeSize"] = {"type": "RANGE", "range": [rng]}
    return b


def size_label(lo, hi):
    return f"{lo:,}+ employees" if hi is None else f"{lo:,} to {hi:,} employees"


def _base_ranges(body):
    """The search's own headcount ranges, cut at AI Ark's size bands."""
    es = (body.get("account") or {}).get("employeeSize")
    if es and (es.get("type") != "RANGE" or not es.get("range")):
        raise JobError("This search's company size filter can't be split automatically. Narrow it to 10,000 contacts or fewer in Lead Search.")
    base = [(int(r.get("start") or 1), r.get("end")) for r in es["range"]] if es else [(1, None)]
    out = []
    for s, e in base:
        for bs, be in SIZE_BANDS:
            lo = max(s, bs)
            ends = [x for x in (e, be) if x is not None]
            hi = min(ends) if ends else None
            if hi is None or lo <= hi:
                out.append((lo, hi))
    return sorted(set(out), key=lambda r: r[0])


def _halves(lo, hi):
    if hi is None:
        return [(lo, lo * 5), (lo * 5 + 1, None)]
    if hi <= lo:
        return None
    m = (lo + hi) // 2
    return [(lo, m), (m + 1, hi)]


def _counted(body, ranges, counter=None):
    counter = counter or count
    with ThreadPoolExecutor(5) as ex:  # AI Ark allows 5 requests a second
        counts = list(ex.map(lambda r: counter(with_size(body, *r)), ranges))
    return [{"lo": lo, "hi": hi, "label": size_label(lo, hi), "count": c} for (lo, hi), c in zip(ranges, counts) if c]


def split(body, n, counter=None):
    """(parts, covered): n contacts spread over company-headcount ranges that don't overlap, each part 10,000 or fewer.
    Each size band gets its share of n; only a band whose share is still over 10,000 is halved and counted again.
    counter: how to count one range (people by default; lib/sources.py counts companies the same way)."""
    top = _counted(body, _base_ranges(body), counter)
    covered = sum(s["count"] for s in top)
    parts = allocate(top, n)
    for _ in range(12):
        big = [s for s in parts if s["n"] > EXPORT_LIMIT]
        if not big:
            break
        for s in big:
            h = _halves(s["lo"], s["hi"])
            if not h:
                raise JobError(f"{s['count']:,} people work at companies of exactly {s['lo']:,} employees, more than one export holds. "
                               "Narrow the search in Lead Search (for example by country).")
            i = parts.index(s)
            parts[i:i + 1] = allocate(_counted(body, h, counter), s["n"])
        if len(parts) > MAX_SLICES:
            raise JobError(f"This list would need more than {MAX_SLICES} exports. Ask for fewer contacts or narrow the search in Lead Search.")
    else:
        raise JobError("Couldn't cut this search into exports of 10,000 or fewer. Narrow it in Lead Search first.")
    return sorted(parts, key=lambda s: s["lo"]), covered


def allocate(slices, n):
    """Spread n contacts over the slices in proportion to their size, so the list keeps the search's mix."""
    covered = sum(s["count"] for s in slices)
    if n >= covered:
        return [dict(s, n=s["count"]) for s in slices]
    out = [dict(s, n=n * s["count"] // covered) for s in slices]
    left = n - sum(s["n"] for s in out)
    for s in sorted(out, key=lambda s: s["count"] - s["n"], reverse=True):
        if left <= 0:
            break
        if s["n"] < s["count"]:
            s["n"] += 1; left -= 1
    return [s for s in out if s["n"]]


# ---------- plan ----------

def plan(search, n):
    n = int(n or 0)
    total = int(search.get("total") or 0)
    if n < 1:
        raise JobError("Say how many contacts to pull.")
    if n > MAX_LIST:
        raise JobError(f"One list holds at most {MAX_LIST:,} contacts. Build it in two searches (for example by region).")
    if total and n > total:
        n = total
    slices, note = None, ""
    chunks = _domain_chunks(search.get("api_body") or {})
    if len(chunks) > 1:
        slices = by_companies(chunks, n)
        n = sum(s["n"] for s in slices)
        note = (f"The search covers {len(chunks)} groups of up to 300 companies (AI Ark's limit), so the list is exported "
                f"in {len(slices)} parts, all at once, into the same list. ")
    elif n > EXPORT_LIMIT:
        asked = n
        slices, covered = split(search["api_body"], n)
        n = sum(s["n"] for s in slices)
        note = (f"AI Ark exports at most {EXPORT_LIMIT:,} at a time, so this list is exported in {len(slices)} parts by company headcount, "
                "all at once, into the same list. ")
        if total and covered < total and asked > covered:
            note += f"{total - covered:,} people in the search have no company headcount in AI Ark, so no part includes them. "
    return {"n": n, "aiark_credits": n, "expected_deliverable": int(n * YIELD), "slices": slices,
            "max": {"leadmagic": n, "icypeas": n, "millionverifier": n, "bounceban": int(n * 0.3)},
            "note": note + "AI Ark charges about 1 credit per exported contact. LeadMagic and Icypeas only run for contacts without an email, "
                    "MillionVerifier only for emails AI Ark didn't verify, BounceBan only for catch-all or unknown. "
                    f"About {int(YIELD * 100)}% of pulled contacts end up deliverable."}


def _domain_chunks(body):
    import leads
    return leads.domain_chunks(body)


def by_companies(chunks, n):
    """Parts for a search over more than 300 companies: one per group of 300, each split again by headcount if it
    alone holds more than one export."""
    with ThreadPoolExecutor(8) as ex:
        counts = list(ex.map(count, chunks))
    groups = [{"body": b, "count": c, "label": f"companies {i * 300 + 1:,} to {i * 300 + len(b['account']['domain']['any']['include']):,}"}
              for i, (b, c) in enumerate(zip(chunks, counts)) if c]
    out = []
    for g in allocate(groups, n):
        if g["n"] <= EXPORT_LIMIT:
            out.append(g)
            continue
        for s in split(g["body"], g["n"])[0]:
            out.append({"body": with_size(g["body"], s["lo"], s["hi"]), "count": s["count"], "n": s["n"], "label": f"{g['label']}, {s['label']}"})
    if len(out) > MAX_PARTS:
        raise JobError(f"This list would need more than {MAX_PARTS} exports. Check fewer companies or ask for fewer contacts.")
    return out


def new_state(search, p, opts):
    body = search["api_body"]
    parts = [{"body": s.get("body") or with_size(body, s["lo"], s["hi"]), "n": s["n"], "label": s["label"]} for s in p["slices"]] \
        if p.get("slices") else [{"body": body, "n": p["n"], "label": ""}]
    return {"n": p["n"], "opts": opts, "api_body": body, "segment": search.get("campaign") or "",
            "signal_job": (search.get("spec") or {}).get("signal_job"),
            "parts": parts, "part": 0, "part_rows": 0,
            "spend": {}, "drops": {}, "notes": [], "page": 0, "rows": 0}


def _part(st):
    """The export being worked on. Jobs saved before parts existed are one part."""
    parts = st.get("parts") or [{"body": st["api_body"], "n": st["n"], "label": ""}]
    return parts[st.get("part") or 0], parts


# ---------- steps ----------

def step(job, budget=40):
    st, t0 = job["state"], time.time()
    stage = job["stage"]
    if stage in ("export", "export_wait", "download"):
        _exports(job, t0, budget)
    elif stage == "dedupe":
        _dedupe(job, t0, budget)
    elif stage == "clean":
        _clean(job)
    elif stage == "waterfall":
        _waterfall(job, t0, budget)
    st.setdefault("timing", {}).setdefault(job["stage"], time.time())  # when each stage started, to see where time goes
    return job


def _charge(st, tool, n):
    if n:
        st["spend"][tool] = st["spend"].get(tool, 0) + n


# ---------- the AI Ark exports: every part at once ----------
# A list over many companies (or more than 10,000 people) is several exports. They used to run one after another, each
# waiting for AI Ark to prepare it. Now every part starts at once (at most ACTIVE_EXPORTS preparing together) and each is
# downloaded as soon as it is ready. Each part keeps its own track id, so a part is never paid for twice.
ACTIVE_EXPORTS = 8
DEAD = ("STUCK_HARD_REFUND", "STUCK_SOFT_REFUND")
EMPTY = ("SEARCH_NO_RESULTS", "NO_EMAILS_FOUND")


def _migrate(st):
    """Jobs saved while one part ran at a time keep that part's export in the top level state."""
    parts = st.setdefault("parts", [{"body": st["api_body"], "n": st["n"], "label": ""}])
    cur = st.get("part") or 0
    for p in parts[:cur]:
        p.setdefault("done", True)
    if st.get("track_id"):
        p = parts[cur]
        p.update(track_id=st.pop("track_id"), export_state=st.pop("export_state", None), statistics=st.pop("statistics", None),
                 next_check=st.pop("next_check", 0), page=st.get("page", 0), rows=st.get("part_rows", 0))
    st.pop("track_id", None)
    return parts


def _start(st, p):
    hook = webhook()
    if not hook:
        raise JobError("AI Ark needs a webhook URL for exports (the Cymate row's aiark_webhook field in Airtable).")
    code, js = http("POST", f"{ARK}/people/export", {**p["body"], "page": 0, "size": p["n"], "webhook": hook}, {"X-TOKEN": key("aiark")})
    if code != 200 or not isinstance(js, dict) or not js.get("trackId"):
        raise JobError(f"AI Ark export error {code}{' for ' + p['label'] if p.get('label') else ''}: {str(js)[:300]}")
    p.update(track_id=js["trackId"], next_check=time.time() + 4, checks=0, page=0, rows=0)


def _status(p):
    code, js = http("GET", f"{ARK}/people/export/{p['track_id']}/statistics", None, {"X-TOKEN": key("aiark")})
    return p, code, js


def _read_status(st, p, code, js):
    state = js.get("state") if isinstance(js, dict) else None
    p["export_state"] = state or code
    if code == 200 and state == "DONE":
        p["statistics"] = js.get("statistics") or {}
        p["ready"] = True
        return
    if state in EMPTY and len(st["parts"]) > 1:
        st["notes"].append(f"{p.get('label') or 'A part'}: AI Ark found no one to export ({state}).")
        p["done"] = True
        return
    if code in (403, 404) or state in DEAD or state in EMPTY:
        raise JobError(f"The AI Ark export{' for ' + p['label'] if p.get('label') else ''} ended without results ({state or code}); AI Ark refunds it.")
    p["errors"] = p.get("errors", 0) + 1 if code != 200 else 0
    if p["errors"] >= 10:
        raise JobError(f"AI Ark status check failed 10 times in a row ({code}). Press Continue later; the export keeps running.")
    p["checks"] = p.get("checks", 0) + 1
    p["next_check"] = time.time() + min(4 + 3 * p["checks"], 20)  # 7, 10, 13 ... then every 20 seconds


PAGE_SIZE, PARALLEL_PAGES = 100, 6
PERSON_KEYS = ("aiark_id", "first", "last", "title", "linkedin", "location", "company", "domain", "industry", "staff", "email", "email_status")


def _download_part(job, p, ex, t0, budget):
    """A ready part's pages, several at a time, saved in order (a step cut short resumes cleanly)."""
    st = job["state"]
    get = lambda pg: http("GET", f"{ARK}/people/export/{p['track_id']}/inquiries?page={pg}&size={PAGE_SIZE}", None, {"X-TOKEN": key("aiark")})
    while time.time() - t0 < budget:
        pages = list(range(p.get("page", 0), p.get("page", 0) + PARALLEL_PAGES))
        for pg, (code, js) in zip(pages, ex.map(get, pages)):
            if code != 200 or not isinstance(js, dict):
                raise JobError(f"AI Ark download error on page {pg} ({code}). Press Continue: downloading again costs nothing.")
            rows = [slim(x, st["segment"]) for x in js.get("content") or []]
            cap = max(0, int(p.get("n") or 0) - p.get("rows", 0)) if p.get("n") else len(rows)
            full = len(rows) >= cap  # the number asked for is the most this part keeps, whatever AI Ark sends
            rows = rows[:cap]
            store.add_rows(job["id"], rows, st["rows"], "raw")
            # the team database: anyone pulling this person later reuses them
            store.put_people([{k: r.get(k) for k in PERSON_KEYS} for r in rows if r.get("aiark_id") and r.get("email")])
            st["rows"] += len(rows)
            p["rows"] = p.get("rows", 0) + len(rows)
            p["page"] = pg + 1
            if js.get("last", True) or not rows or full:  # later pages fetched alongside are empty (or over the cap): dropped
                _charge(st, "aiark", (p.get("statistics") or {}).get("total") or p["rows"])
                p["done"] = True
                return
        store.checkpoint(job)


def _exports(job, t0, budget):
    st = job["state"]
    parts = _migrate(st)
    with ThreadPoolExecutor(PARALLEL_PAGES) as ex:
        while time.time() - t0 < budget:
            # start parts up to ACTIVE_EXPORTS preparing at once; save right after each start (a second export is paid again)
            active = [p for p in parts if p.get("track_id") and not p.get("done")]
            for p in [p for p in parts if not p.get("track_id") and not p.get("done")][:max(0, ACTIVE_EXPORTS - len(active))]:
                _start(st, p)
                store.checkpoint(job)
            due = [p for p in parts if p.get("track_id") and not p.get("ready") and not p.get("done") and time.time() >= p.get("next_check", 0)]
            for p, code, js in ex.map(_status, due):
                _read_status(st, p, code, js)
            for p in [p for p in parts if p.get("ready") and not p.get("done")]:
                _download_part(job, p, ex, t0, budget)
                if time.time() - t0 >= budget:
                    break
            st["part"] = sum(1 for p in parts if p.get("done"))
            st["part_rows"] = 0
            if all(p.get("done") for p in parts):
                job["stage"] = "dedupe"
                return
            job["stage"] = "export_wait"
            store.checkpoint(job)
            waiting = [p.get("next_check", 0) for p in parts if p.get("track_id") and not p.get("ready") and not p.get("done")]
            if waiting and not any(p.get("ready") and not p.get("done") for p in parts) and min(waiting) - time.time() > 3:
                return  # nothing to do for a few seconds: the page or the cron asks again


def slim(p, segment):
    pr, co = p.get("profile") or {}, p.get("company") or {}
    cs = co.get("summary") or {}
    e = ((p.get("email") or {}).get("output") or [{}])[0]
    return {"aiark_id": p.get("id"), "first": pr.get("first_name"), "last": pr.get("last_name"), "title": pr.get("title"),
            "linkedin": (p.get("link") or {}).get("linkedin"), "location": (p.get("location") or {}).get("default"),
            "company": cs.get("name"), "domain": ((co.get("link") or {}).get("domain") or "").lower(),
            "website": (co.get("link") or {}).get("website"), "industry": cs.get("industry"), "staff": (cs.get("staff") or {}).get("total"),
            "hq": ((co.get("location") or {}).get("headquarter") or {}).get("raw_address"),
            "techs": [t.get("name", "").lower() for t in co.get("technologies") or []], "mail": co.get("mail") or [],
            "email": e.get("address"), "email_status": e.get("status"), "mx": (e.get("mx") or {}).get("record"),
            "mx_provider": (e.get("mx") or {}).get("provider"), "email_source": "aiark" if e.get("address") else None,
            "segment": segment}


def _dedupe(job, t0, budget):
    """Emails already in the client's Smartlead campaigns (the CSV export of each campaign)."""
    st = job["state"]
    sl = st.setdefault("sl", {"camps": None, "i": 0, "emails": []})
    if sl["camps"] is None:
        try:
            k = smartlead_key(job["client"])
        except JobError as e:
            st["notes"].append(f"Not checked against Smartlead: {e}")
            job["stage"] = "clean"; return
        code, camps = http("GET", f"{SL}/campaigns/?api_key={k}")
        if code != 200 or not isinstance(camps, list):
            raise JobError(f"Smartlead error {code} listing campaigns")
        sl["camps"] = [c["id"] for c in camps if not any(s in str(c.get("name", "")).lower() for s in SKIP_CAMPAIGNS)]
    k = smartlead_key(job["client"])
    emails = set(sl["emails"])
    get = lambda cid: (cid, *http("GET", f"{SL}/campaigns/{cid}/leads-export?api_key={k}", timeout=120))
    with ThreadPoolExecutor(6) as ex:  # six campaigns at a time
        while sl["i"] < len(sl["camps"]) and time.time() - t0 < budget:
            for cid, code, txt in ex.map(get, sl["camps"][sl["i"]:sl["i"] + 6]):
                if code != 200:
                    sl["emails"] = sorted(emails)
                    raise JobError(f"Smartlead leads export failed for campaign {cid} ({code}). Press Continue to retry.")
                if isinstance(txt, str):
                    for row in csv.DictReader(io.StringIO(txt.lstrip("﻿"))):
                        e = (row.get("email") or "").strip().lower()
                        if e:
                            emails.add(e)
                sl["i"] += 1
    sl["emails"] = sorted(emails)
    if sl["i"] >= len(sl["camps"]):
        st["contacted"] = len(emails)
        job["stage"] = "clean"


def _gateway(r, gateways):
    mx, tech = [], set()
    for g in gateways:
        m, t = GATEWAY_PATTERNS.get(g.lower(), ([g.lower()], [g.lower()]))
        mx += m; tech |= set(t)
    blob = " ".join([r.get("mx") or "", r.get("mx_provider") or "", json.dumps(r.get("mail") or [])]).lower()
    return any(x in blob for x in mx) or bool(tech & set(r.get("techs") or []))


def _person_key(r):
    if r.get("aiark_id"):
        return f"id:{r['aiark_id']}"
    if r.get("linkedin"):
        return f"li:{r['linkedin'].lower().rstrip('/')}"
    return None


def _clean(job):
    st, opts = job["state"], job["state"]["opts"]
    contacted = set((st.get("sl") or {}).get("emails") or [])
    gateways = (_common().CONFIG.get("held_gateways") or [])
    rx = lambda k: re.compile(opts[k], re.I) if opts.get(k) else None
    must, never, ind_not = rx("title_must"), rx("title_not"), rx("industry_not")
    rows = store.get_rows(job["id"], ["raw"])
    if st.get("signal_job"):  # what the signal check found at each lead's company goes with the lead
        import signals
        found = signals.answers_by_domain(st["signal_job"])
        for r in rows:
            if r.get("domain") in found:
                r["signals"] = found[r["domain"]]
    used = store.used_ids(job["client"], [r["aiark_id"] for r in rows if r.get("aiark_id")])
    c, seen_p, seen_e, out = Counter(), set(), set(), []
    for r in rows:
        pid, e = _person_key(r), (r.get("email") or "").strip().lower()
        reason = None
        if (pid and pid in seen_p) or (e and e in seen_e):
            reason = "duplicate"
        elif r.get("aiark_id") in used:
            reason = "already given to this client"
        elif e and e in contacted:
            reason = "already in a client campaign"
        elif (must and not must.search(r.get("title") or "")) or (never and never.search(r.get("title") or "")):
            reason = "off-target title"
        elif ind_not and ind_not.search(r.get("industry") or ""):
            reason = "off-target industry"
        if pid:
            seen_p.add(pid)
        if e:
            seen_e.add(e)
        r["email"] = e or None
        if reason:
            r["stage"], r["why"] = "dropped", reason
        elif _gateway(r, gateways):
            r["stage"], r["why"] = "held", "held: security gateway"
        elif not e:
            r["stage"] = "find"
        elif r.get("email_source") == "aiark" and str(r.get("email_status") or "").upper() == "VALID" and not opts.get("mv_all"):
            r["stage"], r["verify"] = "ready", "aiark_valid"
        else:
            r["stage"] = "verify"
        c[r.get("why") or {"find": "needs an email", "verify": "to verify", "ready": "ready (AI Ark verified)"}[r["stage"]]] += 1
        out.append(r)
    store.set_rows(job["id"], out)
    st["clean"] = dict(c)
    job["stage"] = "waterfall"


# ---------- waterfall ----------

def leadmagic(r):
    code, js = http("POST", "https://api.leadmagic.io/v1/people/email-finder",
                    {"first_name": r.get("first"), "last_name": r.get("last"), "domain": r.get("domain"), "company_name": r.get("company")},
                    {"X-API-Key": key("leadmagic")})
    js = js if isinstance(js, dict) else {}
    if code == 200 and js.get("status") == "valid" and js.get("email"):
        return js["email"].lower(), js.get("credits_consumed", 1)
    return None, js.get("credits_consumed", 0)


def icypeas_submit(r):
    code, js = http("POST", "https://app.icypeas.com/api/email-search",
                    {"firstname": r.get("first"), "lastname": r.get("last"), "domainOrCompany": r.get("domain") or r.get("company")},
                    {"Authorization": key("icypeas")})
    return ((js or {}).get("item") or {}).get("_id") if isinstance(js, dict) else None


def icypeas_read(sid):
    """("found", email) | ("none", None) | ("wait", None) | ("broke", None)"""
    code, js = http("POST", "https://app.icypeas.com/api/bulk-single-searchs/read", {"id": sid}, {"Authorization": key("icypeas")})
    item = ((js or {}).get("items") or [{}])[0] if isinstance(js, dict) else {}
    s = item.get("status")
    if s in ("DEBITED", "FOUND"):
        ems = (item.get("results") or {}).get("emails") or []
        return ("found", ems[0]["email"].lower()) if ems else ("none", None)
    if s == "INSUFFICIENT_FUNDS":
        return "broke", None
    if s in ("DEBITED_NOT_FOUND", "NOT_FOUND"):
        return "none", None
    return "wait", None


def millionverifier(email):
    qs = urllib.parse.urlencode({"api": key("millionverifier"), "email": email, "timeout": 20})
    code, js = http("GET", f"https://api.millionverifier.com/api/v3/?{qs}")
    if code != 200 or not isinstance(js, dict) or js.get("error") or not js.get("result"):
        return None
    return js["result"]


def bounceban(email=None, vid=None):
    """(result | None while verifying, score, id)"""
    h = {"Authorization": key("bounceban")}
    url = ("https://api.bounceban.com/v1/verify/single/status?" + urllib.parse.urlencode({"id": vid})) if vid else \
          ("https://api.bounceban.com/v1/verify/single?" + urllib.parse.urlencode({"email": email}))
    code, js = http("GET", url, None, h)
    js = js if isinstance(js, dict) else {}
    if js.get("status") == "verifying" and js.get("id"):
        return None, None, js["id"]
    return js.get("result") or "unknown", js.get("score"), js.get("id")


def _lookup_key(r):
    return (r.get("linkedin") or f"{r.get('first')} {r.get('last')} @{r.get('domain')}").lower()


def _final(r, v, keep_risky):
    deliverable = v.get("mv") == "ok" or v.get("bb") == "deliverable"
    risky = v.get("bb") == "risky"
    r["verify"] = f"mv:{v.get('mv')}" + (f" bb:{v.get('bb')}({v.get('bb_score')})" if v.get("bb") else "")
    if deliverable or (risky and keep_risky):
        r["stage"] = "ready"
    else:
        r["stage"], r["why"] = "dropped", "risky (catch-all)" if risky else "undeliverable"


def _move(r, st, contacted):
    """One transition of one contact. Returns the spend it caused as a Counter."""
    spend, opts = Counter(), st["opts"]
    stage = r["stage"]
    if stage == "find":
        k = _lookup_key(r)
        hit = store.find_cache_get(k)
        if hit:
            r["email"], r["email_source"] = hit["email"], hit["source"]
        else:
            em, cost = leadmagic(r)
            spend["leadmagic"] += cost
            if em:
                r["email"], r["email_source"] = em, "leadmagic"
                store.find_cache_put(k, em, "leadmagic")
            else:
                sid = icypeas_submit(r)
                if sid:
                    r["stage"], r["icy"], r["tries"], r["next_at"] = "icy_wait", sid, 0, time.time() + 8
                    return spend
                store.find_cache_put(k, None, None)
        if r.get("email"):
            r["stage"], r["found"] = "verify", True
        else:
            r["stage"], r["why"] = "dropped", "no email found"
        return spend
    if stage == "icy_wait":
        res, em = icypeas_read(r["icy"])
        if res == "wait" and r.get("tries", 0) < 15:
            r["tries"], r["next_at"] = r.get("tries", 0) + 1, time.time() + 6
            return spend
        if res == "broke":
            st["notes"].append("Icypeas is out of credits.")
        if res == "found":
            spend["icypeas"] += 1
            r["email"], r["email_source"], r["stage"], r["found"] = em, "icypeas", "verify", True
        else:
            r["stage"], r["why"] = "dropped", "no email found"
        store.find_cache_put(_lookup_key(r), r.get("email"), r.get("email_source"))
        return spend
    if stage == "verify":
        e = r["email"] = (r.get("email") or "").strip().lower()
        if r.get("found") and e in contacted:
            r["stage"], r["why"] = "dropped", "already in a client campaign"
            return spend
        v = store.verify_cache_get(e)
        if not v:
            mv = millionverifier(e)
            if mv is None:
                r["tries"] = r.get("tries", 0) + 1
                if r["tries"] >= 3:
                    r["stage"], r["why"] = "dropped", "verify error"
                else:
                    r["next_at"] = time.time() + 20
                return spend
            spend["millionverifier"] += 1
            v = {"mv": mv}
            if mv in ("catch_all", "unknown"):
                bb, score, vid = bounceban(email=e)
                spend["bounceban"] += 1
                if bb is None:
                    r["stage"], r["bb_id"], r["bb_v"], r["tries"], r["next_at"] = "bb_wait", vid, v, 0, time.time() + 30
                    return spend
                v.update({"bb": bb, "bb_score": score})
            store.verify_cache_put(e, v)
        _final(r, v, opts.get("keep_risky"))
        return spend
    if stage == "bb_wait":
        bb, score, _ = bounceban(vid=r["bb_id"])
        if bb is None and r.get("tries", 0) < 10:
            r["tries"], r["next_at"] = r.get("tries", 0) + 1, time.time() + 30
            return spend
        v = {**(r.pop("bb_v", None) or {}), "bb": bb or "unknown", "bb_score": score}
        store.verify_cache_put(r["email"], v)
        _final(r, v, opts.get("keep_risky"))
    return spend


def _waterfall(job, t0, budget):
    st = job["state"]
    contacted = set((st.get("sl") or {}).get("emails") or [])
    while time.time() - t0 < budget:
        rows = store.get_rows(job["id"], WAITING, limit=WATERFALL_BATCH, due=True)
        if not rows:
            break
        with ThreadPoolExecutor(WORKERS) as ex:
            spends = list(ex.map(lambda r: _safe_move(r, st, contacted), rows))
        for s in spends:
            for k, v in s.items():
                _charge(st, k, v)
        store.set_rows(job["id"], rows)
    counts = store.row_counts(job["id"])
    if not any(counts.get(s) for s in WAITING):
        _finish(job)


def _safe_move(r, st, contacted):
    try:
        return _move(r, st, contacted)
    except JobError:
        raise
    except Exception as e:  # noqa: BLE001 - one bad contact never stops the job; it's retried next step
        r["tries"], r["next_at"], r["error"] = r.get("tries", 0) + 1, time.time() + 30, f"{type(e).__name__}: {e}"[:200]
        if r["tries"] >= 4:
            r["stage"], r["why"] = "dropped", "tool error"
        return Counter()


def _finish(job):
    """Last pass: one row per email, then record who got them (the team database)."""
    st = job["state"]
    ready, seen, dup = store.get_rows(job["id"], ["ready"]), set(), []
    for r in ready:
        if r["email"] in seen:
            r["stage"], r["why"] = "dropped", "duplicate email"; dup.append(r)
        seen.add(r["email"])
    store.set_rows(job["id"], dup)
    for r in ready:
        if r["stage"] == "ready" and r.get("aiark_id"):
            store.put_person(r["aiark_id"], {k: r.get(k) for k in ("aiark_id", "first", "last", "title", "linkedin", "location", "company",
                                                                    "domain", "industry", "staff", "email", "email_status", "email_source")})
            store.mark_used(r["aiark_id"], job["client"], st["segment"], job["search_id"])
    job["stage"], job["status"] = "done", "done"


def summary(job):
    counts = store.row_counts(job["id"])
    drops = Counter()
    for r in store.get_rows(job["id"], ["dropped", "held"]):
        drops[r.get("why") or r["stage"]] += 1
    return {"counts": counts, "drops": dict(drops), "ready": counts.get("ready", 0),
            "working": sum(counts.get(s, 0) for s in WAITING)}


CSV_COLS = ["first", "last", "title", "company", "domain", "email", "email_source", "verify", "linkedin", "location", "industry", "staff", "segment"]


def signal_cols(rows):
    keys = []
    for r in rows:
        for k in (r.get("signals") or {}):
            if k not in keys:
                keys.append(k)
    return keys


def with_signals(r, keys):
    """signal_<key> (what was found), signal_<key>_evidence (the quote) and signal_<key>_link, for the CSV and the copy."""
    out = dict(r)
    for k in keys:
        a = (r.get("signals") or {}).get(k) or {}
        out[f"signal_{k}"] = a.get("signal") if a.get("verdict") == "yes" else ""
        out[f"signal_{k}_evidence"] = a.get("quote") if a.get("verdict") == "yes" else ""
        out[f"signal_{k}_link"] = a.get("url") if a.get("verdict") == "yes" else ""
    return out


def csv_text(job_id, stages=("ready",)):
    rows = store.get_rows(job_id, list(stages))
    keys = signal_cols(rows)
    buf = io.StringIO()
    cols = CSV_COLS + [f"signal_{k}{s}" for k in keys for s in ("", "_evidence", "_link")] + (["why"] if "dropped" in stages else [])
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(with_signals(r, keys))
    return buf.getvalue()
