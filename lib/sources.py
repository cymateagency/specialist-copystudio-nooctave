"""Where a signal check's companies come from (lib/signals.py). Each source has a plan (how many companies, what it
costs) and a collect step that adds companies to the job a page at a time, so a closed tab or a timeout never pays twice.

  aiark     AI Ark company search with the company filters of Lead Search. 0.1 AI Ark credit per company returned.
            AI Ark only lets a search be browsed to its first 10,000 results, so a bigger list is cut by company
            headcount into searches of 10,000 or fewer (the same cut as a big list export, lib/listbuild.py).
  jobs      AI Ark job posts: companies hiring for a role right now. 0.1 credit per post read. The newest post of each
            company is its "hiring" signal (title, link, date). A company with no domain on the post is looked up by its
            LinkedIn page (company search, 0.1 credit) so people search can find it.
  discolike DiscoLike, mostly to expand outreach: companies similar to a few domains (the client's best customers, the
            accounts that replied), narrowed by an ICP description or words on their website. Companies this client already
            got leads from are skipped. $5 per 1,000 companies (ones it already gave us this month are free). Counting is free.
  list      a pasted or uploaded list (BuiltWith, Clay, the client's accounts...). Free.

Prices checked 2026-11-24: AI Ark's x-credit header and balance (company search -0.1 a result, people search -0.5),
DiscoLike's pricing docs.
"""
import datetime as dt
import json, os, re, sys, time, urllib.parse

import store

ARK = "https://api.ai-ark.com/api/developer-portal/v1"
DISCO = "https://api.discolike.com/v1"
COMPANY_CREDIT = 0.1
JOB_CREDIT = 0.1
DISCO_USD = 0.005
BROWSE = 10000              # AI Ark: "results can be browsed up to the first 10,000"
MAX_COMPANIES = 20000
DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
DISCO_FIELD = "DiscoLike API Key"   # column on the Cymate row of the Clients table in Airtable


class JobError(Exception):
    pass


# ---------- outside calls (replaceable in tests) ----------

def ark_http(method, url, body):
    import common
    return common.http(method, url, body, {"X-TOKEN": common.tool_key("aiark")})


def discolike_key():
    key = os.environ.get("DISCOLIKE_API_KEY")
    if key:
        return key
    import common
    try:
        return common._field(common.CONFIG["airtable"]["cymate_record"], DISCO_FIELD, "discolike")
    except SystemExit:
        raise JobError(f"No DiscoLike key yet. Add a '{DISCO_FIELD}' column to the Clients table in Airtable and put the key "
                       f"on the {common.CONFIG['airtable']['cymate_record']} row (or set DISCOLIKE_API_KEY on the server).")


def disco_http(path, params):
    import common
    q = urllib.parse.urlencode(params, doseq=True)
    return common.http("GET", f"{DISCO}{path}?{q}", None, {"x-discolike-key": discolike_key()}, timeout=180)


# ---------- helpers ----------

def clean_domain(s):
    s = str(s or "").strip().lower()
    if not s:
        return None
    if "://" not in s:
        s = "http://" + s
    host = (urllib.parse.urlparse(s).hostname or "").strip(".")
    host = re.sub(r"^www\d?\.", "", host)
    return host if DOMAIN.match(host) else None


def clean_linkedin(u):
    u = str(u or "").strip().lower().split("?")[0].rstrip("/")
    m = re.search(r"linkedin\.com/company/([^/]+)", u)
    return f"https://www.linkedin.com/company/{m.group(1)}" if m else None


def _charge(st, key, amount):
    if amount:
        st["spend"][key] = round(st["spend"].get(key, 0) + amount, 4)


def _add(job, rows):
    """New companies (one row per domain) into the job."""
    st = job["state"]
    c = st["collect"]
    seen = set(c.setdefault("seen", []))
    fresh = []
    for r in rows:
        if r.get("domain") and r["domain"] not in seen:
            seen.add(r["domain"]); fresh.append(r)
    if fresh:
        store.add_rows(job["id"], fresh, st["companies"], "todo")
        st["companies"] += len(fresh)
        c["seen"] = sorted(seen)
    return len(fresh)


def parse_list(text):
    """A pasted list or CSV -> [{domain, name}]. Finds the domain / website column; a plain list is one domain a line."""
    import csv, io
    text = (text or "").lstrip("﻿").strip()
    if not text:
        return []
    lines = text.splitlines()
    head = [h.strip().lower() for h in next(csv.reader([lines[0]]))]
    dcol = next((i for i, h in enumerate(head) if h in ("domain", "company domain", "website", "company website", "url", "company url")), None)
    ncol = next((i for i, h in enumerate(head) if h in ("name", "company", "company name", "account", "account name")), None)
    rows = list(csv.reader(io.StringIO(text)))
    if dcol is not None:
        rows = rows[1:]
    out, seen = [], set()
    for r in rows:
        if not r:
            continue
        raw = r[dcol] if dcol is not None and dcol < len(r) else next((c for c in r if clean_domain(c)), "")
        d = clean_domain(raw)
        if d and d not in seen:
            seen.add(d)
            out.append({"domain": d, "name": (r[ncol].strip() if ncol is not None and ncol < len(r) else "")})
    return out


# ---------- AI Ark company search ----------

def company_body(spec):
    """The company half of a Lead Search spec, as an AI Ark company search body."""
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stages" / "2-lead-list"))
    import aiark_payload
    _, body, _ = aiark_payload.build(spec or {})
    acct = body.get("account") or {}
    if not acct:
        raise JobError("Pick at least one company filter (industry, headcount, HQ location, revenue or keywords).")
    return {"account": acct}


def company_page(body, page, size=100):
    """(total, rows with a website, results returned). Each returned company costs 0.1 credit."""
    code, js = ark_http("POST", f"{ARK}/companies", {**body, "page": page, "size": size})
    if code != 200 or not isinstance(js, dict):
        raise JobError(f"AI Ark company search error {code}: {str(js)[:300]}")
    content = js.get("content") or []
    rows = []
    for c in content:
        s, l = c.get("summary") or {}, c.get("link") or {}
        d = clean_domain(l.get("domain") or l.get("website"))
        if d:
            rows.append({"domain": d, "name": s.get("name") or "", "industry": s.get("industry"),
                         "staff": (s.get("staff") or {}).get("total"), "aiark_company_id": c.get("id"),
                         "linkedin": l.get("linkedin")})
    return int(js.get("totalElements") or 0), rows, len(content)


def company_count(body):
    return company_page(body, 0, 1)[0]


def _aiark_plan(src):
    total = company_count(company_body(src.get("spec")))
    n = min(total, int(src.get("limit") or BROWSE), MAX_COMPANIES)
    note = ""
    if n > BROWSE:
        note = (f"AI Ark shows at most {BROWSE:,} companies a search, so this one is cut by company headcount into searches of "
                f"{BROWSE:,} or fewer. Companies with no headcount in AI Ark can't be reached that way. ")
    return {"companies": n, "aiark_total": total, "aiark_credits": round(n * COMPANY_CREDIT + 0.1, 1), "note": note}


def _aiark_collect(job, t0, budget):
    st = job["state"]
    c = st["collect"]
    body = company_body(st["source"].get("spec"))
    if "slices" not in c:
        total = company_count(body)
        _charge(st, "aiark_credits", 0.1)
        n = min(total, int(st["source"].get("limit") or BROWSE), MAX_COMPANIES)
        c["aiark_total"] = st["aiark_total"] = total
        if n > BROWSE:
            import listbuild
            try:
                parts, _ = listbuild.split(body, n, counter=company_count)
            except listbuild.JobError as e:
                raise JobError(str(e).replace("contacts", "companies").replace("people", "companies"))
            _charge(st, "aiark_credits", 0.1 * 20)  # the headcount counts, about 20 of them
            c["slices"] = [{"lo": p["lo"], "hi": p["hi"], "n": p["n"], "label": p["label"]} for p in parts]
        else:
            c["slices"] = [{"n": n, "label": ""}]
        c.update(i=0, page=0, got=0)
    import listbuild
    while c["i"] < len(c["slices"]) and time.time() - t0 < budget:
        s = c["slices"][c["i"]]
        b = listbuild.with_size(body, s["lo"], s["hi"]) if "lo" in s else body
        total, rows, returned = company_page(b, c["page"], 100)
        _charge(st, "aiark_credits", returned * COMPANY_CREDIT)
        c["got"] += _add(job, rows[: max(0, s["n"] - c["got"])])
        c["page"] += 1
        if not returned or c["got"] >= s["n"] or c["page"] * 100 >= min(total, BROWSE):
            c.update(i=c["i"] + 1, page=0, got=0)
        store.checkpoint(job)  # this page is paid: never buy it twice
    return c["i"] >= len(c["slices"])


# ---------- AI Ark job posts ----------

def _text(values, mode="WORD"):
    return {"any": {"include": {"mode": mode, "content": values}}}


def job_body(f):
    """The CSM's job post filters -> AI Ark job post search body."""
    f = f or {}
    titles = [t for t in f.get("titles") or [] if t.strip()]
    if not titles and not f.get("keywords"):
        raise JobError("Write the job titles to look for (or words in the job description).")
    job = {}
    if titles:
        job["title"] = _text(titles, "WORD")
    if f.get("titles_not"):
        job.setdefault("title", {})["all"] = {"exclude": {"mode": "WORD", "content": f["titles_not"]}}
    if f.get("keywords"):
        job["description"] = _text(f["keywords"], "WORD")
    if f.get("location"):
        job["location"] = _text(f["location"], "WORD")
    if f.get("seniority"):
        job["seniority"] = {"any": {"include": f["seniority"]}}
    if f.get("industries"):
        job["industries"] = {"any": {"include": f["industries"]}}
    if f.get("technologies"):
        job["technologies"] = {"any": {"include": f["technologies"]}}
    if f.get("direct", True):
        job["hiringModel"] = "DIRECT"
    today = dt.date.today()
    days = int(f.get("days") or 30)
    job["postedAt"] = {"type": "RANGE", "range": {"start": (today - dt.timedelta(days=days)).isoformat()}}
    if f.get("open", True):
        job["expiredAt"] = {"type": "RANGE", "range": {"start": today.isoformat()}}
    body = {"job": job}
    excl = [d for d in (clean_domain(x) for x in f.get("exclude_domains") or []) if d][:300]
    if excl:
        body["company"] = {"domain": {"any": {"exclude": excl}}}
    return body


def job_page(body, page, size=100):
    code, js = ark_http("POST", f"{ARK}/job-posts", {**body, "page": page, "size": size})
    if code != 200 or not isinstance(js, dict):
        raise JobError(f"AI Ark job post search error {code}: {str(js)[:300]}")
    return int(js.get("totalElements") or 0), js.get("content") or []


def hiring_answer(p):
    loc = (p.get("location") or {}).get("raw") or (p.get("location") or {}).get("address") or ""
    return {"verdict": "yes", "signal": f"hiring: {p.get('title') or ''}".strip()[:200],
            "quote": f"{p.get('title') or ''}{f' ({loc})' if loc else ''}, posted {p.get('posted_at') or ''}"[:300],
            "url": p.get("url") or "", "via": "job post"}


def _jobs_plan(src):
    f = src.get("jobs") or {}
    total, _ = job_page(job_body(f), 0, 1)
    posts = min(total, int(f.get("max_posts") or 1000), BROWSE)
    return {"companies": posts, "posts_total": total, "posts": posts, "aiark_credits": round(posts * JOB_CREDIT + 0.1, 1),
            "companies_upto": True,
            "note": (f"{total:,} open posts match. Reading {posts:,} of them (newest first) costs {posts * JOB_CREDIT:,.0f} AI Ark "
                     "credits; companies with several posts count once, so there are fewer companies than posts. "
                     + (f"AI Ark shows at most {BROWSE:,} posts a search: narrow the dates or titles to reach the rest. " if total > BROWSE else ""))}


def _jobs_collect(job, t0, budget):
    st = job["state"]
    c = st["collect"]
    f = st["source"].get("jobs") or {}
    body = job_body(f)
    want = min(int(f.get("max_posts") or 1000), BROWSE)
    c.setdefault("page", 0); c.setdefault("posts", 0); c.setdefault("keys", []); c.setdefault("pending", [])
    keys = set(c["keys"])
    while not c.get("posts_done") and time.time() - t0 < budget:
        total, posts = job_page(body, c["page"], 100)
        _charge(st, "aiark_credits", len(posts) * JOB_CREDIT)
        c["posts_total"] = total
        rows = []
        for p in posts[: max(0, want - c["posts"])]:
            co = p.get("company") or {}
            k = co.get("id") or clean_linkedin(co.get("linkedin")) or (co.get("name") or "").lower()
            if not k or k in keys:
                continue
            keys.add(k)
            d = next((x for x in (clean_domain(y) for y in co.get("domains") or []) if x), None)
            row = {"domain": d, "name": co.get("name") or "", "aiark_company_id": co.get("id"), "linkedin": co.get("linkedin"),
                   "answers": {"hiring": hiring_answer(p)}}
            if d:
                rows.append(row)
            elif clean_linkedin(co.get("linkedin")):
                c["pending"].append(row)
            else:
                c["no_site"] = c.get("no_site", 0) + 1
        c["posts"] += len(posts)
        _add(job, rows)
        c["page"] += 1
        c["keys"] = sorted(keys)
        if not posts or c["posts"] >= want or c["page"] * 100 >= min(total, BROWSE):
            c["posts_done"] = True
        store.checkpoint(job)
    while c.get("posts_done") and c["pending"] and time.time() - t0 < budget:
        batch, c["pending"] = c["pending"][:100], c["pending"][100:]
        links = [clean_linkedin(r["linkedin"]) for r in batch]
        _, found, returned = company_page({"account": {"linkedin": {"any": {"include": links}}}}, 0, 100)
        _charge(st, "aiark_credits", returned * COMPANY_CREDIT)
        by_li = {clean_linkedin(r.get("linkedin")): r["domain"] for r in found if r.get("linkedin")}
        rows = []
        for r in batch:
            d = by_li.get(clean_linkedin(r["linkedin"]))
            if d:
                rows.append({**r, "domain": d})
            else:
                c["no_site"] = c.get("no_site", 0) + 1
        _add(job, rows)
        store.checkpoint(job)
    done = c.get("posts_done") and not c["pending"]
    if done and c.get("no_site"):
        st["notes"].append(f"{c['no_site']:,} hiring companies have no website in AI Ark, so they were left out.")
    return done


# ---------- DiscoLike ----------

# DiscoLike's 53 industries (docs.discolike.com/industries), sent as category / negate_category
DISCO_CATEGORIES = [
    "ACCOUNTING", "ADVERTISING_AND_MARKETING", "AGRICULTURE_AND_NATURAL_RESOURCES", "ALCOHOL_AND_TOBACCO", "AUTOMOTIVE",
    "BIG_DATA_AND_ANALYTICS", "BIOTECHNOLOGY", "BLOCKCHAIN_AND_CRYPTOCURRENCY", "BUSINESS_PRODUCTS_AND_SERVICES", "CLOUD_COMPUTING",
    "COMPUTER_HARDWARE_AND_SEMICONDUCTORS", "CONGLOMERATES_SHELL_AND_HOLDING_COMPANIES", "CONSTRUCTION", "CONSUMER_PRODUCTS",
    "CONSUMER_SERVICES", "CYBERSECURITY", "DEFENSE_AND_AEROSPACE", "E-COMMERCE", "EDUCATION", "ENERGY", "ENGINEERING",
    "ENTERTAINMENT", "ENVIRONMENTAL_SERVICES", "FASHION_TEXTILE_AND_APPAREL", "FINANCIAL_SERVICES", "FOOD_AND_BEVERAGE",
    "GAMING_AND_ESPORTS", "GOVERNMENT_SERVICES", "HEALTHCARE", "HOSPITALITY", "HUMAN_RESOURCES", "INSURANCE", "IT_SERVICES", "LEGAL",
    "MANUFACTURING", "MEDIA", "MINING_AND_METALS", "NONPROFIT_AND_PHILANTHROPY", "OIL_AND_GAS", "PHARMACEUTICALS",
    "PRIVATE_EQUITY_AND_VENTURE_CAPITAL", "REAL_ESTATE", "RENEWABLE_ENERGY", "RESTAURANTS", "RETAIL", "SAAS", "SECURITY", "SOFTWARE",
    "SPORTS_AND_RECREATION", "SUPPLY_CHAIN_AND_PROCUREMENT", "TELECOMMUNICATIONS", "TRAVEL", "WELLNESS_AND_LIFESTYLE"]
DISCO_MODELS = ["B2B", "B2C", "B2G", "G2B", "G2C", "D2C", "C2C", "C2B"]
DISCO_RELEVANCE = ["MAX_RELEVANCE", "BALANCED", "MAX_COVERAGE"]
# Any other DiscoLike filter, typed by the CSM as name=value (several values separated by ";"). Left out on purpose:
# valid_mx and exclude_domain (not wanted by the team), and paging / deprecated knobs the job sets itself.
DISCO_ADVANCED = {
    "negate_icp_text": "text", "negate_phrase_match": "list", "negate_country": "list", "geo": "list", "bbox": "list",
    "lat": "one", "lon": "one", "radius": "one", "min_digital_footprint": "one", "max_digital_footprint": "one", "start_date": "one",
    "sub_industry": "list", "negate_sub_industry": "list", "negate_business_model": "list", "social": "list", "negate_social": "list",
    "language": "list", "negate_language": "list", "redirect": "one", "exclude_leadgen": "one", "subdomain": "list",
    "negate_subdomain": "list", "inclusion_query_id": "list", "exclusion_query_id": "list", "icp_prompt": "text",
    "auto_icp_text": "one", "auto_phrase_match": "one", "retrieval": "one"}
# what /v1/count does not take (lookalikes, ICP text, ranking and paging)
COUNT_SKIP = {"domain", "negate_domain", "icp_text", "negate_icp_text", "icp_prompt", "relevance", "max_records", "offset",
              "min_similarity", "exclude_domain", "auto_icp_text", "auto_phrase_match", "retrieval"}
REVENUE = {"<1M": "0,1000000", "1-10M": "1000000,10000000", "10-100M": "10000000,100000000", "100M-1B": "100000000,1000000000",
           "1B+": "1000000000+", "10M+": "10000000+", "100M+": "100000000+"}


def _doms(xs, n):
    return [d for d in (clean_domain(x) for x in xs or []) if d][:n]


def parse_advanced(text):
    """'name=value' lines -> {name: value or [values]}. Only DiscoLike filters we allow; a wrong name is an error."""
    out = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise JobError(f"Advanced filter '{line}' needs the form name=value.")
        k, v = (x.strip() for x in line.split("=", 1))
        if k not in DISCO_ADVANCED:
            raise JobError(f"'{k}' isn't a DiscoLike filter we can send here. Allowed: {', '.join(sorted(DISCO_ADVANCED))}.")
        if DISCO_ADVANCED[k] == "list":
            out[k] = [x.strip() for x in v.split(";") if x.strip()]
        else:
            out[k] = v
    return out


def disco_params(f, for_count=False, skip=()):
    """The CSM's DiscoLike filters -> /v1/discover query (or /v1/count when for_count)."""
    f = f or {}
    p = {}
    doms = _doms(f.get("domains"), 10)
    if doms:
        p["domain"] = doms
    neg = _doms(f.get("not_like"), 10)
    if neg:
        p["negate_domain"] = neg
    if f.get("icp_text"):
        p["icp_text"] = f["icp_text"][:4000]
    if f.get("phrases"):
        p["phrase_match"] = [x for x in f["phrases"] if len(x.lstrip("+")) >= 3][:20]
    if f.get("country"):
        p["country"] = [c.upper() for c in f["country"]]
    if f.get("states"):
        if len(p.get("country") or []) != 1:
            raise JobError("States need exactly one country (for example US).")
        p["state"] = f["states"][:100]
    for key, name in (("categories", "category"), ("categories_not", "negate_category")):
        vals = [c.upper() for c in f.get(key) or []]
        bad = [c for c in vals if c not in DISCO_CATEGORIES]
        if bad:
            raise JobError(f"Unknown DiscoLike industry: {', '.join(bad)}.")
        if vals:
            p[name] = vals
    models = [m.upper() for m in f.get("business_model") or []]
    if any(m not in DISCO_MODELS for m in models):
        raise JobError(f"Business model must be one of {', '.join(DISCO_MODELS)}.")
    if models:
        p["business_model"] = models
    if f.get("employee_range"):
        p["employee_range"] = f["employee_range"]
    if f.get("revenue"):
        rv = REVENUE.get(f["revenue"], f["revenue"])
        if not re.match(r"^\d*,\d*$|^\d+\+$", rv):
            raise JobError("Revenue must be a range like 1000000,10000000 or 1000000000+.")
        p["revenue_range"] = rv
    for key, name in (("tech", "tech_stack"), ("tech_not", "negate_tech_stack")):
        vals = _doms(f.get(key), 20)
        if vals:
            p[name] = vals
    if f.get("min_similarity") not in (None, ""):
        p["min_similarity"] = max(0, min(int(f["min_similarity"]), 99))
    excl = sorted(skip)
    if excl:
        p["exclude_domain"] = excl[:100]  # DiscoLike takes 100; the rest are dropped after
    p["min_digital_footprint"] = 25
    p["exclude_leadgen"] = "true"
    p.update(parse_advanced(f.get("advanced")))
    if not (p.get("domain") or p.get("icp_text") or p.get("phrase_match") or p.get("icp_prompt")):
        raise JobError("Give DiscoLike the domains to find lookalikes of (or an ICP description, or words on their website).")
    rel = (f.get("relevance") or "BALANCED").upper()
    if rel != "NONE":
        if rel not in DISCO_RELEVANCE:
            raise JobError(f"Relevance must be one of {', '.join(DISCO_RELEVANCE)} or NONE.")
        p["relevance"] = rel
    p["max_records"] = max(5, min(int(f.get("max_records") or 500), BROWSE))
    if for_count:
        p = {k: v for k, v in p.items() if k not in COUNT_SKIP}
    return p


def _disco_plan(src):
    f = src.get("discolike") or {}
    params = disco_params(f)
    n = params["max_records"]
    upto, why = None, ""
    cp = disco_params(f, for_count=True)
    if set(cp) - {"min_digital_footprint", "exclude_leadgen"}:  # count needs at least one real filter
        try:
            code, js = disco_http("/count", cp)
            if code == 200 and isinstance(js, dict):
                upto = int(js.get("count") or 0)
            else:
                why = f"DiscoLike couldn't count these filters ({code}). "
        except JobError:
            raise
        except Exception:  # noqa: BLE001 - the count is a hint; the search itself still works without it
            why = "DiscoLike's count didn't answer. "
    if upto is not None:
        n = min(n, upto)
    return {"companies": n, "discolike_usd": round(n * DISCO_USD, 2), "discolike_match": upto, "companies_upto": True,
            "note": "DiscoLike charges $5 per 1,000 companies it returns (ones it already gave us this month are free). "
                    + (f"The filters alone match {upto:,} companies; the lookalikes and ICP text then rank them and keep the closest. " if upto is not None else why)}


def _disco_collect(job, t0, budget):
    st = job["state"]
    if st["collect"].get("disco_done"):  # already pulled (and paid) in a step that was cut off
        return True
    f = st["source"].get("discolike") or {}
    used = store.used_domains(job["client"])
    code, js = disco_http("/discover", disco_params(f, skip=used))
    if code == 403:
        raise JobError(f"DiscoLike: not enough balance for this many companies ({str(js)[:200]}). Ask for fewer or top up.")
    if code != 200 or not isinstance(js, list):
        raise JobError(f"DiscoLike error {code}: {str(js)[:300]}")
    _charge(st, "discolike_usd", len(js) * DISCO_USD)
    seeds = {clean_domain(x) for x in f.get("domains") or []}
    rows, skipped = [], 0
    for b in js:
        d = clean_domain(b.get("domain"))
        if d in used or d in seeds:
            skipped += d in used
            continue
        if d:
            rows.append({"domain": d, "name": b.get("name") or "", "staff": b.get("employees"),
                         "industry": ", ".join(list((b.get("industry_groups") or {}).keys())[:2]),
                         "similarity": b.get("similarity"), "description": (b.get("description") or "")[:300]})
    _add(job, rows)
    st["collect"]["disco_done"] = True
    store.checkpoint(job)  # DiscoLike is paid per company: one pull per job
    if used:
        st["notes"].append(f"Skipped the companies {job['client']} already got leads from ({len(used):,} known"
                           + (f", {skipped:,} of them came back from DiscoLike" if skipped else "") + ").")
    return True


# ---------- the two entry points ----------

def plan(src):
    """{companies, cost fields, note, ...} without spending more than one AI Ark count (0.1 credit)."""
    t = src.get("type")
    if t == "list":
        rows = parse_list(src.get("text"))
        if not rows:
            raise JobError("No company domains found. Paste one domain or website a line, or a CSV with a domain or website column.")
        if len(rows) > MAX_COMPANIES:
            raise JobError(f"At most {MAX_COMPANIES:,} companies per check.")
        return {"companies": len(rows), "_rows": rows, "note": ""}
    if t == "aiark":
        return _aiark_plan(src)
    if t == "jobs":
        return _jobs_plan(src)
    if t == "discolike":
        return _disco_plan(src)
    raise JobError("Pick where the companies come from.")


def collect(job, t0, budget):
    """One step of getting the companies. True when every company is in."""
    t = job["state"]["source"].get("type")
    job["state"].setdefault("collect", {})
    return {"aiark": _aiark_collect, "jobs": _jobs_collect, "discolike": _disco_collect}[t](job, t0, budget)
