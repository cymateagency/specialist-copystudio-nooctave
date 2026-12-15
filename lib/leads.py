"""Lead search for the GTM Terminal: build the AI Ark payload, show it, count it, send it for review, and pull it.

The CSM always sees two payloads:
  - in-app payload: paste in AI Ark > People Search > Search Payload > In-App Payload > Apply Search, to check the
    people themselves.
  - API body: what this server sends. It never changes after the search is sent for review.
If the CSM changes filters inside AI Ark, they copy the API Payload tab back and it replaces our API body.

Costs (checked 2026-11-24 on AI Ark's x-credit header): people search costs 0.5 credit per person RETURNED, so the
preview asks for 10 people (5 credits), not a page of 100; exporting one person with a verified email costs about
1 credit. Every search page and every exported person is saved in the team database (lib/store.py), so a second
CSM, or a second campaign, reuses them instead of paying again. A person already given to the client is skipped.
"""
import copy, hashlib, json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stages" / "2-lead-list"))
import aiark_payload  # noqa: E402
import store  # noqa: E402

ARK = "https://api.ai-ark.com/api/developer-portal/v1"
PAGE = 100
PREVIEW = 10     # people the preview shows; each returned person costs 0.5 AI Ark credit
MAX_PULL = 200   # per-person export inside one server request; bigger lists use the stage 2 bulk export
DOMAIN_CHUNK = 300   # AI Ark takes at most 300 company domains in one search (account.domain.any.include)
STATUSES = ("pending", "approved", "changes", "pulled")


class LeadError(Exception):
    pass


# ---------- AI Ark access (replaceable in tests) ----------

def _headers():
    # Airtable's key first: it is the one kept current (a stale AI_ARK_API_KEY env var gave 401s)
    import common
    try:
        key = common.tool_key("aiark")
    except (SystemExit, Exception):
        key = os.environ.get("AI_ARK_API_KEY")
        if not key:
            raise
    return {"X-TOKEN": key}


def _http(method, url, body):
    import common
    return common.http(method, url, body, _headers())


HTTP = _http


# ---------- payloads ----------

LABELS = {  # in-app payload key -> AI Ark filter name, as the CSM sees it in People Search
    "include_latest_title": "Job title (current) · include",
    "exclude_latest_title": "Job title (current) · exclude",
    "all_latest_title": "Job title (current) · must have all",
    "include_seniority": "Seniority · include",
    "exclude_seniority": "Seniority · exclude",
    "include_department_and_function": "Department & function",
    "time_in_current_job_role": "Time in current role",
    "time_in_current_company": "Time in current company",
    "time_in_work_experience": "Total work experience",
    "include_skills": "Skills · include",
    "exclude_skills": "Skills · exclude",
    "location_include": "Contact location · include",
    "location_exclude": "Contact location · exclude",
    "location_include_account": "Company HQ location · include",
    "location_exclude_account": "Company HQ location · exclude",
    "employee_size_predefined": "Company headcount",
    "employee_size_custom": "Company headcount (custom)",
    "annual_revenue_predefined": "Company revenue",
    "include_industry": "Industry · include",
    "exclude_industry": "Industry · exclude",
    "company_type_include_any": "Company type · include",
    "company_type_exclude": "Company type · exclude",
    "include_technologies": "Technologies · include",
    "exclude_technologies": "Technologies · exclude",
    "include_products_and_services": "Products & services · include",
    "exclude_products_and_services": "Products & services · exclude",
    "naics_include_any": "NAICS · include",
    "naics_exclude_any": "NAICS · exclude",
    "funding_type": "Funding type",
    "companies_include_keywords": "Company keywords",
}
SKIP = {"exact_match", "latest_active_job_title_only", "companies_include_keywords_sources_search_match"}


def _fmt(v):
    if isinstance(v, list):
        return ", ".join(_fmt(x) for x in v)
    if isinstance(v, dict):
        if "years" in str(v):
            lo, hi = (v.get("from") or {}).get("years"), (v.get("to") or {}).get("years")
            return f"{lo or 0}+ years" if hi is None else f"{lo or 0} to {hi} years"
        if set(v) <= {"min", "max"}:
            return f"{v.get('min', 1)} to {v.get('max', 'any')}"
        return " ".join(str(x) for x in (v.get("continent"), v.get("country"), v.get("state")) if x) or json.dumps(v)
    return str(v)


def filters(inapp):
    """The in-app payload as AI Ark filter names, in the order the People Search panel lists them."""
    out = []
    match = inapp.get("exact_match") or {}
    for k, label in LABELS.items():
        if inapp.get(k):
            m = match.get(k)
            out.append({"filter": label, "value": _fmt(inapp[k]) + (f"  ({m.title()} Match)" if m else "")})
    for k, v in inapp.items():
        if k not in LABELS and k not in SKIP and v:
            out.append({"filter": k, "value": _fmt(v)})
    return out


def build(spec, api_payload=None):
    """spec (stage 2 list spec) -> both payloads. api_payload: the API Payload tab the CSM copied back from AI Ark."""
    inapp, body, api_only = aiark_payload.build(spec or {})
    source = "spec"
    if api_payload:
        if isinstance(api_payload, str):
            api_payload = json.loads(api_payload[api_payload.find("{"):])
        body = aiark_payload.approve(api_payload, spec)
        source = "ai_ark"
    body = {k: v for k, v in body.items() if k not in ("page", "size")}
    sig = (spec or {}).get("signal_job")
    if sig:  # only the companies that passed this campaign's signal check (lib/signals.py)
        import signals
        try:
            doms = signals.passing_domains(sig)
        except signals.JobError as e:
            raise LeadError(str(e))
        if not doms:
            raise LeadError("No company passed the signal check yet, so there is no one to search for.")
        body.setdefault("account", {})["domain"] = {"any": {"include": doms}}
        api_only = list(api_only) + [f"Only the {len(doms):,} companies that passed the signal check {sig} "
                                     f"(not in the in-app payload: AI Ark's app can't take a list of companies)."
                                     + (f" AI Ark takes {DOMAIN_CHUNK} companies a search, so this one runs as "
                                        f"{-(-len(doms) // DOMAIN_CHUNK)} searches." if len(doms) > DOMAIN_CHUNK else "")]
    return {"inapp": inapp, "api_body": body, "api_only": api_only, "filters": filters(inapp), "source": source}


def domain_chunks(body):
    """A search limited to more than 300 companies, as searches of 300 companies or fewer (same filters otherwise)."""
    doms = (((body.get("account") or {}).get("domain") or {}).get("any") or {}).get("include") or []
    if len(doms) <= DOMAIN_CHUNK:
        return [body]
    out = []
    for i in range(0, len(doms), DOMAIN_CHUNK):
        b = copy.deepcopy(body)
        b["account"]["domain"] = {"any": {"include": doms[i:i + DOMAIN_CHUNK]}}
        out.append(b)
    return out


def body_key(body, page):
    raw = json.dumps({k: v for k, v in body.items() if k not in ("page", "size")}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24] + f":{page}"


# ---------- AI Ark search, cached ----------

def slim(p):
    pr, co = p.get("profile") or {}, p.get("company") or {}
    cs = co.get("summary") or {}
    return {"aiark_id": p.get("id"), "first": pr.get("first_name"), "last": pr.get("last_name"), "title": pr.get("title"),
            "linkedin": (p.get("link") or {}).get("linkedin"), "location": (p.get("location") or {}).get("default"),
            "company": cs.get("name"), "domain": ((co.get("link") or {}).get("domain") or "").lower(),
            "industry": cs.get("industry"), "staff": (cs.get("staff") or {}).get("total")}


def search_page(body, page=0, fresh=False, size=PAGE):
    """One page of results (0.5 credit per person returned). Saved for 7 days; returns (total, rows, from_cache).
    A search over more than 300 companies is several AI Ark searches; its pages follow one another."""
    chunks = domain_chunks(body)
    if len(chunks) == 1:
        return _one_page(body, page, fresh, size)
    with ThreadPoolExecutor(5) as ex:  # counts: one person each (0.5 credit), AI Ark allows 5 requests a second
        totals = [t for t, _, _ in ex.map(lambda b: _one_page(b, 0, fresh, 1), chunks)]
    total = sum(totals)
    for b, t in zip(chunks, totals):
        pages = -(-t // size)
        if page < pages:
            return (total, *_one_page(b, page, fresh, size)[1:])
        page -= pages
    return total, [], True


def _one_page(body, page=0, fresh=False, size=PAGE):
    key = body_key(body, page) + ("" if size == PAGE else f":s{size}")
    if not fresh:
        hit = store.get_page(key)
        if hit:
            return hit["total"], hit["rows"], True
    st, js = HTTP("POST", f"{ARK}/people", {**body, "page": page, "size": size})
    if st != 200 or not isinstance(js, dict):
        raise LeadError(f"AI Ark search error {st}: {str(js)[:300]}")
    rows = [slim(p) for p in js.get("content") or []]
    store.put_page(key, js.get("totalElements") or 0, rows)
    return js.get("totalElements") or 0, rows, False


def export_person(row):
    """Verified email for one person (about 1 AI Ark credit). None if AI Ark has no valid email."""
    st, full = HTTP("POST", f"{ARK}/people/export/single", {"id": row["aiark_id"]})
    if st != 200 or not isinstance(full, dict):
        return None
    e = ((full.get("email") or {}).get("output") or [{}])[0]
    person = {**row, "email": e.get("address"), "email_status": e.get("status")}
    store.put_person(row["aiark_id"], person)  # saved even without an email, so nobody pays for this person again
    if not e.get("address") or str(e.get("status", "")).upper() not in ("VALID", "DELIVERABLE", "OK", ""):
        return None
    return person


# ---------- actions ----------

def preview(args):
    """Payloads + count + sample, and how much of the first page is already saved. Free."""
    b = build(args.get("spec"), args.get("api_payload"))
    total, rows, cached = search_page(b["api_body"], 0, fresh=bool(args.get("fresh")), size=PREVIEW)
    ids = [r["aiark_id"] for r in rows]
    saved = store.get_people(ids)
    used = store.used_ids(args.get("client") or "", ids) if args.get("client") else {}
    return {**b, "total": total, "sample": rows[:8], "page_size": len(rows), "from_cache": cached,
            "saved_people": len(saved), "already_used": len(used), "db": store.status()}


def _event(s, who, what, note=None):
    ev = list(s.get("events") or [])
    ev.append({"at": time.time(), "who": who or "", "what": what, **({"note": note} if note else {})})
    return ev


def submit(args):
    """CSM sends the search for review. The API body is frozen from here on."""
    client, who = (args.get("client") or "").strip(), (args.get("who") or "").strip()
    if not client or not who:
        raise LeadError("client and who are required")
    n = int(args.get("n") or 0)
    if not 1 <= n <= MAX_PULL:
        raise LeadError(f"n (how many leads to pull) must be 1 to {MAX_PULL}")
    b = build(args.get("spec"), args.get("api_payload"))
    total, _, _ = search_page(b["api_body"], 0, size=PREVIEW)
    prev = store.get_search(args["id"]) if args.get("id") else None
    if prev and prev["status"] not in ("changes", "pending"):
        raise LeadError(f"this search is {prev['status']}; start a new one")
    s = dict(prev or {})
    s.update(client=client, campaign=(args.get("campaign") or "").strip(), created_by=s.get("created_by") or who,
             status="pending", spec=args.get("spec") or {}, inapp=b["inapp"], api_body=b["api_body"], api_only=b["api_only"],
             total=total, n=n, note=args.get("note") or "", reviewer=args.get("reviewer") or s.get("reviewer") or "")
    s["events"] = _event(s, who, "resubmitted" if prev else "submitted", args.get("note"))
    s = store.save_search(s)
    notify(s, "submitted")
    return {"search": view(s)}


def review(args):
    """Reviewer: approve, edit (approve with a changed spec or AI Ark API payload), or send back with a comment."""
    s = store.get_search(args.get("id") or "")
    if not s:
        raise LeadError("search not found")
    if s["status"] != "pending":
        raise LeadError(f"this search is {s['status']}, not waiting for review")
    act, who, note = args.get("decision"), (args.get("who") or "").strip(), args.get("note") or ""
    if not who:
        raise LeadError("who is required")
    if act == "approve":
        s.update(status="approved", reviewer=who, review_note=note)
        s["events"] = _event(s, who, "approved", note)
    elif act == "edit":
        b = build(args.get("spec") or s["spec"], args.get("api_payload"))
        before = s["api_body"]
        s.update(status="approved", reviewer=who, review_note=note, spec=args.get("spec") or s["spec"],
                 inapp=b["inapp"], api_body=b["api_body"], api_only=b["api_only"], n=int(args.get("n") or s["n"]))
        s["total"] = search_page(b["api_body"], 0, size=PREVIEW)[0]
        s["events"] = _event(s, who, "edited and approved", note)
        s["events"][-1]["before"] = before
    elif act == "send_back":
        if not note:
            raise LeadError("say what to change")
        s.update(status="changes", reviewer=who, review_note=note)
        s["events"] = _event(s, who, "sent back", note)
    else:
        raise LeadError("decision must be approve, edit or send_back")
    s = store.save_search(s)
    notify(s, s["status"])
    return {"search": view(s)}


def pull(args):
    """Pull an approved search with its exact API body: saved people first, then pay only for new ones."""
    s = store.get_search(args.get("id") or "")
    if not s:
        raise LeadError("search not found")
    if s["status"] != "approved":
        raise LeadError("only an approved search can be pulled")
    client, n = s["client"], s["n"]
    exclude = {d.lower() for d in (args.get("exclude_domains") or [])}
    used = store.used_ids(client)
    leads, reused, paid, skipped_used, no_email, page = [], 0, 0, 0, 0, 0
    total = None
    while len(leads) < n:
        total, rows, _ = search_page(s["api_body"], page)
        if not rows:
            break
        cand = [r for r in rows if r.get("aiark_id") and r["aiark_id"] not in used and r.get("domain") not in exclude]
        skipped_used += sum(1 for r in rows if r.get("aiark_id") in used)
        saved = store.get_people([r["aiark_id"] for r in cand])
        todo = []
        for r in cand:
            if len(leads) >= n:
                break
            if r["aiark_id"] in saved:
                p = saved[r["aiark_id"]]
                if p.get("email"):
                    leads.append(p); reused += 1
            else:
                todo.append(r)
        i = 0
        with ThreadPoolExecutor(8) as ex:
            while len(leads) < n and i < len(todo):  # pay only for as many as are still needed
                batch = todo[i:i + n - len(leads)]
                i += len(batch)
                for p in ex.map(export_person, batch):
                    paid += 1
                    if p:
                        leads.append(p)
                    else:
                        no_email += 1
        page += 1
        if page * PAGE >= (total or 0) or page > 50:
            break
    for p in leads:
        store.mark_used(p["aiark_id"], client, s.get("campaign"), s["id"])
    s["status"] = "pulled"
    s["events"] = _event(s, args.get("who"), "pulled", f"{len(leads)} leads: {reused} reused from the database, {paid} exports paid")
    s = store.save_search(s)
    clean = [{k: v for k, v in p.items() if not k.startswith("_")} for p in leads]
    return {"search": view(s), "leads": clean, "reused": reused, "aiark_credits": paid, "no_email": no_email,
            "skipped_already_used": skipped_used, "total": total}


def view(s):
    s = dict(s)
    s["filters"] = filters(s.get("inapp") or {})
    doms = (((s.get("api_body") or {}).get("account") or {}).get("domain") or {}).get("any", {}).get("include") or []
    if doms:
        s["filters"].append({"filter": "Companies (signal check)", "value": f"{len(doms):,} companies that passed {(s.get('spec') or {}).get('signal_job', '')}"})
    return s


def get(args):
    s = store.get_search(args.get("id") or "")
    if not s:
        raise LeadError("search not found")
    out = {"search": view(s)}
    if s["status"] in ("pulled", "approved"):  # a quick pull, or a full list built from it (lib/listbuild.py)
        leads = store.search_leads(s["id"])
        if leads or s["status"] == "pulled":
            out["leads"] = leads
    return out


def list_(args):
    return {"searches": [view(s) for s in store.list_searches(args.get("client"), args.get("status"))], "db": store.status()}


# ---------- Slack ----------

def notify(s, what):
    """Post to the review channel when SLACK_WEBHOOK_URL is set. Never blocks the action if Slack fails."""
    hook = os.environ.get("SLACK_WEBHOOK_URL")
    if not hook:
        return False
    site = os.environ.get("GTM_SITE_URL", "").rstrip("/")
    link = f"{site}/leads.html#{s['id']}" if site else s["id"]
    text = {
        "submitted": f"Lead search for *{s['client']}* by {s['created_by']}: {s['total']:,} match, pull {s['n']}. Review: {link}",
        "approved": f"Lead search for *{s['client']}* approved by {s['reviewer']}. {link}",
        "changes": f"Lead search for *{s['client']}* sent back by {s['reviewer']}: {s.get('review_note')}. {link}",
    }.get(what)
    if not text:
        return False
    try:
        import requests
        requests.post(hook, json={"text": text}, timeout=10)
        return True
    except Exception:  # noqa: BLE001
        return False


ACTIONS = {"preview": preview, "submit": submit, "review": review, "pull": pull, "get": get, "list": list_}
