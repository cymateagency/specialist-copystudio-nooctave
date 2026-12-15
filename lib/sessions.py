"""Sessions: one client + one job to do (a "journey"), saved for the team, so a CSM can stop, switch clients and come back.

A session stores only what it can't work out: client, journey, campaign name, who, the lead search it uses and, when
the CSM picked the companies first (lib/signals.py: a website check, job posts, DiscoLike lookalikes or a list), that
signal check. Picking the companies is optional: a CSM who goes straight to the lead search skips it. When the client's
approved context says the campaign's signal needs it (lib/targeting.py), the step is recommended instead, and "next"
sends the CSM there first.
Every step's state is read live from the work itself (the approved context, the search's review, the list, Copy
Studio, the emails and setup jobs), so the bar on every page always tells the truth.
"""
import re, time, uuid
from urllib.parse import quote

import store
import targeting

JOURNEYS = {
    "onboarding": {"name": "Full onboarding", "steps": ["context", "companies", "leads", "copy", "setup"],
                   "about": "A new client from scratch: client context, lead list, copy, Smartlead setup."},
    "campaign": {"name": "Campaign creation and setup", "steps": ["companies", "leads", "copy", "setup"],
                 "about": "A client we already onboarded: a new lead list, its copy and the Smartlead campaign."},
    "leads": {"name": "Just the lead list", "steps": ["companies", "leads"], "about": "Build, review and export a lead list."},
    "copy": {"name": "Just the copy", "steps": ["copy"], "about": "Write and approve the copy in Copy Studio."},
    "setup": {"name": "Just the setup", "steps": ["setup"], "about": "A finished list and copy into a Smartlead draft."},
}
STEP_NAMES = {"context": "Client context", "pmf": "PMF matrix", "companies": "Target companies", "leads": "Lead list", "copy": "Copy",
              "setup": "Smartlead setup"}
# Home lets the CSM pick any of these (Onboarding = context + pmf). The session runs them in this order; picking the
# lead list also brings the optional "Target companies" step in front of it.
TASKS = ["context", "pmf", "leads", "copy", "setup"]
ORDER = ["context", "pmf", "companies", "leads", "copy", "setup"]


def _steps_of(s):
    t = [k for k in (s.get("tasks") or []) if k in TASKS]
    if not t:
        return (JOURNEYS.get(s.get("journey")) or JOURNEYS["onboarding"])["steps"]
    return [k for k in ORDER if k in t]


def _name_of(s):
    t = [k for k in (s.get("tasks") or []) if k in TASKS]
    if not t:
        return (JOURNEYS.get(s.get("journey")) or JOURNEYS["onboarding"])["name"]
    names = ["Onboarding" if k == "context" and "pmf" in t else STEP_NAMES[k] for k in t if not (k == "pmf" and "context" in t)]
    return " + ".join(names)
OPTIONAL = {"companies"}   # shown in the bar, but "next" never sends the CSM there unless they started it


class SessionError(Exception):
    pass


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80]


def create(args):
    client, journey, who = (args.get("client") or "").strip(), args.get("journey"), (args.get("who") or "").strip()
    tasks = [k for k in TASKS if k in (args.get("tasks") or [])]
    if not client:
        raise SessionError("Pick the client first.")
    if tasks:
        journey = "custom"
    elif journey not in JOURNEYS:
        raise SessionError("Pick what you're doing.")
    if not who:
        raise SessionError("Write your name first.")
    s = {"id": "ss_" + uuid.uuid4().hex[:10], "client": client, "journey": journey, "tasks": tasks, "campaign": (args.get("campaign") or "").strip(),
         "created_by": who, "created_at": time.time(), "search_id": args.get("search_id") or None,
         "signal_job_id": args.get("signal_job_id") or None, "skip_companies": False, "archived": False}
    store.set_doc("sessions/" + s["id"].replace("_", "-"), s, who)
    return {"session": view(s)}


def _get(sid):
    d = store.get_doc("sessions/" + str(sid or "").replace("_", "-"))
    if not d:
        raise SessionError("That session doesn't exist anymore. Start a new one from Home.")
    return {**d["data"], "updated_at": d["updated_at"], "updated_by": d["updated_by"]}


def update(args):
    s = _get(args.get("id"))
    for k in ("search_id", "campaign", "archived", "signal_job_id", "skip_companies", "brief"):
        if k in args:
            s[k] = args[k]
    store.set_doc("sessions/" + s["id"].replace("_", "-"), {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")}, args.get("who") or "")
    return {"session": view(_get(s["id"]))}


def get(args):
    return {"session": view(_get(args.get("id")))}


def _save(s, who=""):
    store.set_doc("sessions/" + s["id"].replace("_", "-"), {k: v for k, v in s.items() if k not in ("updated_at", "updated_by")}, who)


def hint(args):
    """Work out (or refresh) whether this session's campaign needs its target companies picked first. One Claude call,
    only when the saved answer is missing or stale."""
    s = _get(args.get("id"))
    if args.get("fresh") or targeting.due(s):
        try:
            s["hint"] = targeting.recommend(s["client"], s.get("campaign") or "")
        except Exception as e:  # noqa: BLE001 - the step just stays optional; the CSM can still pick companies by hand
            return {"session": view(s), "error": f"Couldn't read the context for a recommendation: {type(e).__name__}: {str(e)[:200]}"}
        _save(s, args.get("who") or "")
        s = _get(s["id"])
    return {"session": view(s)}


def delete(args):
    """Removes the session, and with it the work that would otherwise fill the next session for this client: the Copy
    Studio copy and the PMF matrix (backed up under trash/, unless another open session uses the same client).
    The lead search, list, emails and Smartlead jobs stay."""
    if not (args.get("who") or "").strip():
        raise SessionError("Write your name first.")
    s = _get(args.get("id"))
    store.delete_doc("sessions/" + s["id"].replace("_", "-"))
    cleared = []
    others = []
    for r in store.q("SELECT path FROM docs WHERE path LIKE ?", ("sessions/%",)):
        try:
            o = _get(r["path"].split("/", 1)[1])
        except SessionError:
            continue
        if o.get("client") == s["client"] and not o.get("archived"):
            others.append(o["id"])
    if args.get("clear", True) and not others:
        sl, ts = slug(s["client"]), int(time.time())
        for kind in ("studios", "pmf"):
            d = store.get_doc(f"{kind}/{sl}")
            if d:
                store.set_doc(f"trash/{kind}/{sl}-{ts}", d.get("data") or {}, args.get("who") or "")
                store.delete_doc(f"{kind}/{sl}")
                cleared.append(kind)
    return {"deleted": s["id"], "cleared": cleared}


def list_(args):
    rows = store.q("SELECT path FROM docs WHERE path LIKE ? ORDER BY updated_at DESC LIMIT ?", ("sessions/%", int(args.get("limit") or 30)))
    out = []
    for r in rows:
        try:
            s = _get(r["path"].split("/", 1)[1])
        except SessionError:
            continue
        if not s.get("archived"):
            out.append(view(s))
    return {"sessions": out, "journeys": JOURNEYS}


# ---------- step states, read from the work ----------

def _search(s):
    if s.get("search_id"):
        return store.get_search(s["search_id"])
    return None


def _job(search_id, kind):
    if not search_id:
        return None
    js = store.list_jobs(search_id=search_id, kind=kind, limit=1)
    return js[0] if js else None


def steps(s):
    client, sl = s["client"], slug(s["client"])
    out = {}
    ctx = (store.get_doc("context/" + sl) or {}).get("data") or {}
    if ctx.get("status") == "approved":
        out["context"] = {"state": "done", "label": "Approved", "url": f"/context.html?client={client}"}
    elif ctx.get("context_md"):
        out["context"] = {"state": "doing", "label": "Draft: review and approve it", "url": f"/context.html?client={client}"}
    else:
        out["context"] = {"state": "todo", "label": "Form, matrix, calls into the context", "url": f"/context.html?client={client}"}

    pmf = (store.get_doc("pmf/" + sl) or {}).get("data") or {}
    if pmf.get("status") == "approved":
        out["pmf"] = {"state": "done", "label": "Approved: in the client context", "url": f"/pmf.html?client={client}"}
    elif pmf.get("markdown"):
        out["pmf"] = {"state": "doing", "label": "Draft: check it with the client", "url": f"/pmf.html?client={client}"}
    else:
        out["pmf"] = {"state": "todo", "label": "Groups, angles and the first tests", "url": f"/pmf.html?client={client}"}

    srch = _search(s)
    sig = store.get_job(s["signal_job_id"]) if s.get("signal_job_id") else None
    if sig:
        url = f"/signals.html#{sig['id']}"
        if sig["status"] == "done":
            import signals
            n = signals.summary(sig)["passing"]
            out["companies"] = {"state": "done", "label": f"{n:,} " + ("company passes" if n == 1 else "companies pass"), "url": url}
        elif sig["stage"] == "waiting":
            out["companies"] = {"state": "waiting", "label": "Read the trial and approve", "url": url}
        elif sig["status"] == "running":
            out["companies"] = {"state": "doing", "label": "Getting and checking companies", "url": url}
        else:
            out["companies"] = {"state": "doing", "label": f"Check {sig['status']}", "url": url}
    elif s.get("skip_companies") or srch:
        out["companies"] = {"state": "done", "label": "Skipped: searched all of AI Ark", "url": "/signals.html#new"}
    else:
        h = s.get("hint") or {}
        if not targeting.context(client):
            out["companies"] = {"state": "todo", "label": "Optional: approve the client context to know if this campaign needs it",
                                "url": "/signals.html#new"}
        elif h.get("needed") and h.get("options"):
            o = h["options"][0]
            out["companies"] = {"state": "todo", "recommended": True, "label": f"Recommended: {o.get('signal') or o.get('label')}",
                                "why": h.get("why") or o.get("why"), "url": "/signals.html#new"}
        elif h and not h.get("no_context"):
            out["companies"] = {"state": "todo", "label": "Not needed: AI Ark's filters cover this campaign", "why": h.get("why"),
                                "url": "/signals.html#new"}
        else:
            out["companies"] = {"state": "todo", "label": "Optional: by signal, job posts or lookalikes", "url": "/signals.html#new"}
    lj = _job(srch["id"], "list") if srch else None
    if not srch:
        out["leads"] = {"state": "todo", "label": "Build the search", "url": "/leads.html#new"}
    elif srch["status"] == "pending":
        out["leads"] = {"state": "waiting", "label": "Sent for revision: paste the revised payload", "url": f"/leads.html#{srch['id']}"}
    elif srch["status"] == "changes":
        out["leads"] = {"state": "doing", "label": "Changes asked: fix and resend", "url": f"/leads.html#{srch['id']}"}
    elif lj and lj["status"] == "done":
        n = store.row_counts(lj["id"]).get("ready", 0)
        out["leads"] = {"state": "done", "label": f"{n:,} verified leads", "url": f"/build.html?search={srch['id']}#list"}
    elif srch["status"] == "pulled" and not lj:
        out["leads"] = {"state": "done", "label": f"Quick pull: {srch.get('n') or ''} leads", "url": f"/leads.html#{srch['id']}"}
    elif lj:
        out["leads"] = {"state": "doing", "label": "Exporting and verifying" if lj["status"] == "running" else f"List {lj['status']}",
                        "url": f"/build.html?search={srch['id']}#list"}
    else:
        out["leads"] = {"state": "doing", "label": "Approved: build the list", "url": f"/build.html?search={srch['id']}#list"}

    studio = (store.studio_doc(client, s.get("campaign"), (srch or {}).get("campaign")) or {}).get("data") or {}
    written = any((v.get("versions") or [{}])[v.get("current") or 0].get("email1") for v in studio.get("variants") or [])
    ej = _job(srch["id"], "emails") if srch else None
    with_leads = "leads" in _steps_of(s)
    copy_url = f"/copy.html?client={client}" + (f"&campaign={quote(s.get('campaign') or '')}" if s.get("campaign") else "") + (f"&search={srch['id']}" if srch else "")
    if ej and ej["status"] == "done":
        out["copy"] = {"state": "done", "label": "Each lead's emails written", "url": f"/build.html?search={srch['id']}#emails"}
    elif ej:
        out["copy"] = {"state": "waiting" if ej["stage"] == "waiting" else "doing",
                       "label": "Read the 5-lead sample" if ej["stage"] == "waiting" else "Writing each lead's emails",
                       "url": f"/build.html?search={srch['id']}#emails"}
    elif written and with_leads and lj and lj["status"] == "done":
        out["copy"] = {"state": "doing", "label": "Copy written: once the client approves, write each lead's emails",
                       "url": copy_url, "then": f"/build.html?search={srch['id']}#emails"}
    elif written:
        out["copy"] = {"state": "done" if not with_leads else "doing", "label": "Copy written" if not with_leads else "Copy written: waiting for the list",
                       "url": copy_url}
    else:
        out["copy"] = {"state": "todo", "label": "Write Short A and Short B", "url": copy_url}

    sj = _job(srch["id"], "setup") if srch else None
    if sj and sj["status"] == "done":
        out["setup"] = {"state": "done", "label": f"Draft campaign {sj['state'].get('campaign_id')}", "url": f"/build.html?search={srch['id']}#setup"}
    elif sj:
        out["setup"] = {"state": "waiting" if sj["stage"] == "waiting" else "doing",
                        "label": "Check the plan and build" if sj["stage"] == "waiting" else "Building in Smartlead",
                        "url": f"/build.html?search={srch['id']}#setup"}
    elif ej and ej["status"] == "done":
        out["setup"] = {"state": "todo", "label": "Plan the Smartlead draft", "url": f"/build.html?search={srch['id']}#setup"}
    else:
        out["setup"] = {"state": "todo", "label": "Needs the list and each lead's emails",
                        "url": f"/build.html?search={srch['id']}#setup" if srch else "/leads.html#list"}
    return out


def view(s):
    # Target companies is no longer its own step: the lead list starts with a brief that decides whether companies are
    # picked first (leads.html). While a companies check runs, the lead list step shows it.
    keys = [k for k in _steps_of(s) if k != "companies"]
    st = steps(s)
    comp = st["companies"]
    if "leads" in keys and st["leads"]["state"] == "todo":
        if s.get("signal_job_id") and comp["state"] in ("doing", "waiting"):
            st["leads"] = {**comp, "label": "Target companies: " + comp["label"]}
        elif s.get("signal_job_id") and comp["state"] == "done":
            st["leads"] = {"state": "doing", "label": f"Target companies picked ({comp['label']}): build the people search", "url": "/leads.html#new"}
        else:
            st["leads"] = {**st["leads"], "label": "Describe the campaign, then build the search"}
    order = [{"key": k, "name": STEP_NAMES[k], "optional": k in OPTIONAL and not st[k].get("recommended"), **st[k]} for k in keys]
    nxt = next((x for x in order if x["state"] != "done" and not (x["optional"] and x["state"] == "todo")), None)
    return {**{k: s.get(k) for k in ("id", "client", "journey", "tasks", "campaign", "created_by", "created_at", "search_id", "signal_job_id",
                                     "skip_companies", "updated_at", "updated_by")},
            "hint": None, "hint_due": False, "brief": s.get("brief"),
            "companies_done": bool(s.get("signal_job_id")) and comp["state"] == "done",
            "journey_name": _name_of(s), "steps": order, "next": nxt, "done": sum(1 for x in order if x["state"] == "done"), "total": len(order)}


ACTIONS = {"create": create, "get": get, "list": list_, "update": update, "delete": delete, "hint": hint}
