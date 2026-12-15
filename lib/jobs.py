"""Background jobs: company signals (lib/signals.py), the full list (lib/listbuild.py), each lead's emails
(lib/emailrun.py) and the Smartlead setup (lib/smartsetup.py).

A job runs in short steps. The page calls "step" while it's open, and on Vercel a cron calls it every minute, so a
closed tab doesn't stop it. A lock makes sure two callers never run the same step at once. Every paid action is
saved before the next one, so nothing is paid twice.

Paid jobs start only after the CSM confirms the cost shown by "plan" (the page sends confirm: true).
"""
import time, traceback

import store
import listbuild
import emailrun
import smartsetup
import signals
import sources

KINDS = {"list": listbuild, "emails": emailrun, "setup": smartsetup, "signals": signals}
BUDGET = {"list": 40, "emails": 200, "setup": 200, "signals": 200}
# A step stops starting new work after its budget, but the call it started last can run on: an email agent takes
# about 70 s. So a step can last budget + OVERRUN, and that must fit in the function's maxDuration (300 s in vercel.json).
OVERRUN = 75
CRON_SECONDS = 285   # what the cron run may use of its 300 s
MIN_STEP = 20        # less time left than this: the job waits for the next minute
ACTIVE = ("running",)


class JobError(Exception):
    pass


def _slug(s):
    import re
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80]


def _event(job, who, what):
    job["state"].setdefault("events", []).append({"at": time.time(), "who": who or "", "what": what})


# ---------- create ----------

def plan(args):
    kind = args.get("kind")
    if kind == "list":
        s = _search(args)
        p = listbuild.plan(s, args.get("n"))
        p["slices"] = [{k: v for k, v in x.items() if k != "body"} for x in p["slices"]] if p.get("slices") else p.get("slices")
        return {"plan": p}
    if kind == "emails":
        lj = _job(args.get("list_job_id"), "list")
        if lj["status"] != "done":
            raise JobError("The list isn't finished yet.")
        n = store.row_counts(lj["id"]).get("ready", 0)
        studio = (store.studio_doc(lj["client"], store.campaign_of_search(lj["search_id"])) or {}).get("data") or {}
        copy = emailrun.snapshot(studio)
        return {"plan": emailrun.plan(n, args.get("mode") or "all", len(copy["variants"])), "variants": [v["tag"] for v in copy["variants"]]}
    if kind == "setup":
        return {"plan": {"cost": "Smartlead setup costs no credits."}}
    if kind == "signals":
        p = _signals_plan(args)
        p.pop("_rows", None)
        return {"plan": p}
    raise JobError("kind must be list, emails, setup or signals")


def create(args):
    kind, who = args.get("kind"), (args.get("who") or "").strip()
    if not who:
        raise JobError("Write your name first.")
    if not args.get("confirm"):
        raise JobError("Confirm the cost first.")
    if kind == "list":
        s = _search(args)
        if s["status"] not in ("approved", "pulled"):
            raise JobError("Only an approved search can be built.")
        running = [j for j in store.list_jobs(search_id=s["id"], kind="list") if j["status"] in ACTIVE]
        if running:
            raise JobError("A list for this search is already being built.")
        p = listbuild.plan(s, args.get("n"))
        opts = {k: args.get(k) for k in ("title_must", "title_not", "industry_not", "keep_risky", "mv_all") if args.get(k)}
        job = {"kind": "list", "search_id": s["id"], "client": s["client"], "status": "running", "stage": "export",
               "created_by": who, "state": listbuild.new_state(s, p, opts)}
    elif kind == "emails":
        lj = _job(args.get("list_job_id"), "list")
        if lj["status"] != "done":
            raise JobError("The list isn't finished yet.")
        if not args.get("client_approved_by"):
            raise JobError("Say who confirmed the client approved this copy.")
        studio = (store.studio_doc(lj["client"], store.campaign_of_search(lj["search_id"])) or {}).get("data") or {}
        copy = emailrun.snapshot(studio)
        mode = args.get("mode") if args.get("mode") in ("all", "rotate") else "all"
        job = {"kind": "emails", "search_id": lj["search_id"], "client": lj["client"], "status": "running", "stage": "sample",
               "created_by": who, "state": {"list_job_id": lj["id"], "copy": copy, "mode": mode, "spend": {},
                                            "client_approved_by": args["client_approved_by"]}}
    elif kind == "setup":
        ej = _job(args.get("email_job_id"), "emails")
        if ej["status"] != "done":
            raise JobError("Each lead's emails aren't finished yet.")
        spec = args.get("spec") or {}
        job = {"kind": "setup", "search_id": ej["search_id"], "client": ej["client"], "status": "running", "stage": "plan",
               "created_by": who, "state": {"email_job_id": ej["id"], "copy": ej["state"]["copy"], "mode": ej["state"]["mode"], "spec": spec}}
        store.set_doc("setup/" + _slug(ej["client"]), {k: spec.get(k) for k in ("type", "signature", "mailboxes", "subsequence", "schedule")}, who)
    elif kind == "signals":
        if not (args.get("client") or "").strip():
            raise JobError("Pick the client first.")
        src = args.get("source") or {}
        qs = _questions(args)
        p = sources.plan(src) if src.get("type") == "list" else {}  # other sources count again as they collect
        st = signals.new_state({k: src.get(k) for k in SOURCE_KEYS}, qs, args.get("rule"), args.get("search"),
                               (args.get("campaign") or "").strip())
        ppl = args.get("people") if isinstance(args.get("people"), dict) else {}
        st["people"] = {k: ppl[k] for k in ("titles", "seniority", "department", "person_location") if ppl.get(k)}  # who to contact there
        job = {"kind": "signals", "search_id": "", "client": args["client"].strip(), "status": "running",
               "stage": ("trial" if qs else "done") if src.get("type") == "list" else "collect", "created_by": who, "state": st}
        if job["stage"] == "done":
            job["status"] = "done"
        if src.get("type") == "list":
            st["companies"] = len(p["_rows"])
    else:
        raise JobError("kind must be list, emails, setup or signals")
    _event(job, who, "started")
    job = store.save_job(job)
    if kind == "signals" and job["state"]["source"].get("type") == "list":
        store.add_rows(job["id"], p["_rows"], 0, "todo")
    if kind == "emails":
        rows = emailrun.rows_from(store.get_rows(job["state"]["list_job_id"], ["ready"]))
        store.add_rows(job["id"], rows, 0, "todo")
    return {"job": view(job)}


SOURCE_KEYS = ("type", "spec", "limit", "label", "jobs", "discolike")


def _questions(args):
    """Questions are optional: with none, the companies go straight to Lead Search (no Claude cost)."""
    return signals.clean_questions(args.get("questions"), optional=True)


def _signals_plan(args):
    """Companies to check and what it costs: the source (AI Ark credits, DiscoLike dollars) and the Claude check
    (the 20-company trial first). Counting costs at most one AI Ark result (0.1 credit); DiscoLike counts for free."""
    src = args.get("source") or {}
    search = args.get("search") or "fallback"
    qs = _questions(args)
    p = sources.plan(src)
    n = p["companies"]
    if not n:
        raise JobError("No companies match. Widen the filters.")
    t = min(signals.TRIAL, n) if qs else 0
    full = signals.estimate(n, search) if qs else {"usd": 0, "usd_max": 0}
    note = p.get("note") or ""
    if qs:
        note += ("Reading websites is free. Claude Haiku costs about $0.001 a company; a web search for a site that blocks "
                 "reading costs about 2 cents. The trial shows what the rest will really cost before you run it.")
    elif src.get("type") == "jobs":
        note += "No questions: every hiring company goes to Lead Search with its job post as the signal. No Claude cost."
    else:
        note += "No questions: every company goes straight to Lead Search. No Claude cost."
    return {**p, "trial": t, "trial_cost": signals.estimate(t, search), "full_cost": full, "note": note}


def _search(args):
    s = store.get_search(args.get("search_id") or "")
    if not s:
        raise JobError("No such search.")
    return s


def _job(jid, kind=None):
    j = store.get_job(jid or "")
    if not j or (kind and j["kind"] != kind):
        raise JobError("No such job.")
    return j


# ---------- run ----------

def step(args, budget=None):
    """budget: seconds this step may start new work for (default BUDGET[kind]); the cron passes less when its own
    time is running out."""
    j = _job(args.get("id"))
    if j["status"] not in ACTIVE:
        return {"job": view(j)}
    mod = KINDS[j["kind"]]
    b = min(budget, BUDGET[j["kind"]]) if budget else BUDGET[j["kind"]]
    if not store.lock_job(j["id"], b + OVERRUN):
        return {"job": view(j), "busy": True}
    try:
        mod.step(j, b)
        j["state"].pop("error", None)
    except Exception as e:  # noqa: BLE001 - the job keeps its saved progress; Continue retries this step
        known = isinstance(e, (listbuild.JobError, emailrun.JobError, smartsetup.SetupError, signals.JobError))
        if not known:
            traceback.print_exc()
        j["state"]["error"] = str(e) if known else f"{type(e).__name__}: {e}"
        j["status"] = "error"
    finally:
        store.save_job(j)
        store.unlock_job(j["id"])
    return {"job": view(store.get_job(j["id"]))}


def act(args):
    """CSM decisions on a job: approve the sample, build in Smartlead, continue after an error, stop, retry failed."""
    j, a, who = _job(args.get("id")), args.get("do"), (args.get("who") or "").strip()
    if not who:
        raise JobError("Write your name first.")
    if a == "continue":
        if j["status"] in ("error", "stopped"):
            j["status"] = "running"
    elif a == "stop":
        j["status"] = "stopped"
    elif a == "approve_sample" and j["kind"] == "emails" and j["stage"] == "waiting":
        j["stage"] = "write"
    elif a == "retry_failed" and j["kind"] == "emails":
        n = emailrun.retry_failed(j)
        if n:
            j["status"] = "running"
    elif a == "retry_failed" and j["kind"] == "signals":
        if signals.retry_failed(j):
            j["status"] = "running"
    elif a == "approve_trial" and j["kind"] == "signals" and j["stage"] == "waiting":
        if not args.get("confirm"):
            raise JobError("Confirm the cost first.")
        j["stage"] = "check"
    elif a == "retry_trial" and j["kind"] == "signals" and j["stage"] in ("waiting", "trial"):
        try:
            signals.retry_trial(j, args.get("questions"), args.get("search"), args.get("rule"))
        except signals.JobError as e:
            raise JobError(str(e))
    elif a == "build" and j["kind"] == "setup" and j["stage"] == "waiting":
        if j["status"] == "blocked":
            raise JobError("The checklist has failures. Fix them and plan again.")
        j["stage"] = "build"
    elif a == "update_followups" and j["kind"] == "setup" and j["status"] == "done":
        try:
            smartsetup.update_followups(j)
        except smartsetup.SetupError as e:
            raise JobError(str(e))
    elif a == "replan" and j["kind"] == "setup" and j["stage"] in ("waiting",):
        j["state"]["spec"] = args.get("spec") or j["state"]["spec"]
        j["stage"], j["status"] = "plan", "running"
    else:
        raise JobError(f"can't {a} this job now")
    _event(j, who, a)
    store.save_job(j)
    return {"job": view(store.get_job(j["id"]))}


def view(j, rows=False):
    st = j["state"]
    out = {k: j.get(k) for k in ("id", "kind", "search_id", "client", "status", "stage", "created_by", "created_at", "updated_at")}
    out.update({"spend": st.get("spend") or {}, "error": st.get("error"), "events": st.get("events") or [], "notes": st.get("notes") or []})
    counts = store.row_counts(j["id"])
    out["counts"] = counts
    if j["kind"] == "list":
        out.update({"n": st.get("n"), "export_state": st.get("export_state"), "downloaded": st.get("rows"),
                    "contacted": st.get("contacted"), "clean": st.get("clean"), "opts": st.get("opts"),
                    "parts": [{"label": p.get("label"), "n": p.get("n"), "state": p.get("export_state"), "rows": p.get("rows") or 0,
                               "done": bool(p.get("done")), "ready": bool(p.get("ready"))} for p in st.get("parts") or []],
                    "part": st.get("part") or 0, "timing": st.get("timing") or {}})
        if j["stage"] in ("waterfall", "done"):
            out["summary"] = listbuild.summary(j)
    elif j["kind"] == "emails":
        out.update({"mode": st.get("mode"), "variants": [v["tag"] for v in st["copy"]["variants"]], "list_job_id": st.get("list_job_id"),
                    "client_approved_by": st.get("client_approved_by")})
        if j["stage"] in ("waiting", "write", "done", "sample"):
            out["sample"] = [{"idx": r["idx"], "first": r.get("first"), "last": r.get("last"), "title": r.get("title"),
                              "company": r.get("company"), "emails": r.get("emails") or {}}
                             for r in store.get_rows(j["id"], ["done", "failed"], limit=emailrun.SAMPLE + 3)]
    elif j["kind"] == "signals":
        out.update({k: st.get(k) for k in ("questions", "fixed", "rule", "search", "campaign", "companies", "aiark_total", "trial_usd", "trial_n", "people")})
        out["source"] = {k: (st.get("source") or {}).get(k) for k in ("type", "limit", "label")}
        c = st.get("collect") or {}
        out["collect"] = {k: c.get(k) for k in ("posts", "posts_total", "no_site")} | {"pending": len(c.get("pending") or []),
                                                                                     "slices": len(c.get("slices") or [])}
        out["summary"] = signals.summary(j)
        if j["stage"] in ("waiting", "trial"):
            out["full_estimate"] = signals.full_estimate(j)
        out["trial_rows"] = [{k: r.get(k) for k in ("idx", "stage", "domain", "name", "linkedin", "answers", "site", "usd", "error")}
                             for r in store.get_rows(j["id"], ["done", "failed"], limit=signals.TRIAL)]
    elif j["kind"] == "setup":
        out.update({k: st.get(k) for k in ("spec", "checks", "preview", "preview_lead", "leads_ready", "leads_removed", "campaign_id", "mailbox_note",
                                           "subsequence_id", "upload_totals", "done", "status_in_smartlead", "batches")})
    return out


def get(args):
    return {"job": view(_job(args.get("id")))}


def list_(args):
    return {"jobs": [view(j) for j in store.list_jobs(search_id=args.get("search_id"), kind=args.get("kind"), limit=args.get("limit") or 30)]}


def run_due(limit=20, seconds=CRON_SECONDS, clock=time.time):
    """Cron: one step of each running job, the least recently stepped first so none is left behind. A step is only
    started when it can finish before the function is cut off, with a budget cut to the time left; the rest wait for
    the next minute."""
    t0, done, later = clock(), [], []
    for j in store.list_jobs(status="running", limit=limit, oldest_first=True):
        left = seconds - (clock() - t0) - OVERRUN
        if left < MIN_STEP:
            later.append(j["id"])
            continue
        done.append(step({"id": j["id"]}, budget=left)["job"]["id"])
    return {"stepped": done, "next_minute": later}


def csv_(args):
    j = _job(args.get("id"))
    if j["kind"] == "signals":
        which = "passing" if args.get("rows") == "passing" else "all"
        return {"csv": signals.csv_text(j["id"], which == "passing"), "name": f"{_slug(j['client'])}-signals-{j['id']}-{which}.csv"}
    if j["kind"] != "list":
        raise JobError("No such job.")
    stages = ("dropped", "held") if args.get("rows") == "dropped" else ("ready",)
    return {"csv": listbuild.csv_text(j["id"], stages), "name": f"{_slug(j['client'])}-{j['id']}-{args.get('rows') or 'ready'}.csv"}


def signature(args):
    """The signature the setup form starts with: the SOP closers, and the website and sender title from the client context."""
    client = (args.get("client") or "").strip()
    if not client:
        raise JobError("Pick the client first.")
    return {"signature": smartsetup.signature_defaults(client)}


def signal_rows(args):
    """The checked companies of a signal check, for the results table."""
    j, rows = signals.results(args.get("id"), bool(args.get("passing")), limit=int(args.get("limit") or 2000))
    keep = ("idx", "stage", "domain", "name", "industry", "staff", "linkedin", "answers", "site", "passes", "error")
    return {"rows": [{k: r.get(k) for k in keep} for r in rows], "questions": j["state"]["questions"], "fixed": j["state"].get("fixed") or []}


ACTIONS = {"signature": signature, "signal_rows": signal_rows, "csv": csv_, "plan": plan, "create": create, "step": step, "act": act, "get": get, "list": list_}
