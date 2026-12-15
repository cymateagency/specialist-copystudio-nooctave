"""Does this campaign need its target companies picked first? Read from the client's approved context.

The approved client context (Client context page) has a Signals section and an ICP brief: one column per target group with
its signal, which signals AI Ark can't filter on, and which group runs first. Claude reads them with the session's
campaign name and answers:

  needed     whether the campaign's signal needs the companies picked before the people search (a job post, something on
             the company's website, lookalikes), or AI Ark's own filters are enough
  options    1 to 3 ways to pick them, the first one recommended, each ready to fill the Target companies page:
               jobs       AI Ark job posts (hiring for a role)
               website    AI Ark company search + a yes/no question about the company's website or news
               discolike  companies similar to given domains
               none       AI Ark filters are enough

One call per client context and campaign (Sonnet 5.5, about 3 cents), saved on the session: it runs again only when the
context is approved again or the campaign changes.
"""
import json, os, re, time

import store

MODEL = os.environ.get("TARGETING_MODEL") or "claude-sonnet-5-5"
EMP = ["1-10", "11-20", "21-50", "51-100", "101-200", "201-500", "501-1000", "1001-2000", "2001-5000", "5001-10000", "10001+"]
SOURCES = ["jobs", "website", "discolike", "none"]


class TargetingError(Exception):
    pass


def _client():
    import anthropic
    return anthropic.Anthropic(timeout=120, max_retries=2)


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80]


def context(client):
    """The client's approved context doc, or None."""
    d = store.get_doc("context/" + _slug(client))
    data = (d or {}).get("data") or {}
    return data if data.get("status") == "approved" and data.get("context_md") else None


def _section(md, name):
    m = re.search(rf"^## {name}.*?(?=^## |\Z)", md or "", re.S | re.M)
    return m.group(0).strip() if m else ""


def _schema():
    from sources import DISCO_CATEGORIES
    s = lambda: {"type": "string"}
    arr = lambda item=None: {"type": "array", "items": item or {"type": "string"}}
    obj = lambda props: {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}
    option = obj({
        "label": s(), "source": {"type": "string", "enum": SOURCES}, "signal": s(), "why": s(),
        "rule": {"type": "string", "enum": ["any", "all"]},
        "jobs": obj({"titles": arr(), "titles_not": arr(), "keywords": arr(), "location": arr(), "industries": arr(), "days": {"type": "integer"}}),
        "aiark": obj({"industries": arr(), "industries_not": arr(), "us_only": {"type": "boolean"},
                      "employee_presets": arr({"type": "string", "enum": EMP}), "revenue": {"type": "string", "enum": ["", "10M+", "25M+"]}}),
        "questions": arr(obj({"label": s(), "question": s()})),
        "discolike": obj({"domains": arr(), "icp_text": s(), "phrases": arr(), "country": arr(), "employee_range": s(),
                          "categories": arr({"type": "string", "enum": DISCO_CATEGORIES})}),
    })
    return obj({"needed": {"type": "boolean"}, "group": s(), "why": s(), "options": arr(option)})


PROMPT = """You plan the lead list for Cymate, an outbound agency. Decide how to pick the TARGET COMPANIES for this campaign, before the people search.

The people search is AI Ark: it filters on industry, headcount, revenue, location, job titles, seniority and time in the current role (so "new leader in the last 2 months" IS covered by AI Ark: that is not a reason to pick companies first). Everything else about a company (hiring for a role right now, something it announced, adopted or launched, a deal) AI Ark can't filter on, and the companies must be picked first with one of:
- jobs: AI Ark job posts, companies with a live post for a role (best for "hiring for X" signals). Titles as written on job posts, location as text (e.g. "United States"), industries = the group's LinkedIn industry names (exact, e.g. "Banking", "Financial Services") so only that market's posts are read, days = how recent (30 by default).
- website: AI Ark company search with the group's company filters, then a yes/no question Claude answers from each company's website and news (best for "announced / adopted / launched X" signals). Industries are LinkedIn industry names (AI Ark uses them). Questions: 1 or 2, specific about what counts as yes, with a short label.
- discolike: companies similar to a few domains (best when the brief asks for lookalikes of customers). Domains from the context only.
- none: AI Ark's own filters are enough for this campaign's signal.

Campaign: {campaign}
If the campaign name doesn't name a group, use the group the brief recommends running first.

Answer for that group:
- needed: true when its signal (Tier 1 first) needs the companies picked first.
- options: 1 to 3, the recommended one first (Tier 1 signal), then the next tier's if it needs a different source. Every field present: empty lists or "" where it doesn't apply. "signal" is the signal in a few words; "why" one short sentence a CSM reads in the session bar, citing the brief.
- Use the group's industries, size, revenue and region from the brief for the company filters; never list an industry in both include and exclude. Never invent domains, names or facts.
- rule: "any" when the signal is "this OR that" (a company passes with one yes), "all" when every question must be yes.

CLIENT: {client}

SIGNALS (client context):
{signals}

MARKET (client context):
{market}

ICP BRIEF:
{icp}"""


def ask(client, campaign, ctx):
    prompt = PROMPT.format(campaign=campaign or "(no name yet)", client=client, signals=_section(ctx["context_md"], "Signals") or "(none)",
                           market=_section(ctx["context_md"], "Market") or "(none)", icp=(ctx.get("icp_md") or "(none)")[:20000])
    r = _client().messages.create(model=MODEL, max_tokens=6000, messages=[{"role": "user", "content": prompt}],
                                  output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _schema()}})
    if r.stop_reason == "refusal":
        raise TargetingError("Claude declined to read this context.")
    text = "".join(b.text for b in r.content if b.type == "text")
    return json.loads(text)


def prefill(opt):
    """One option -> what the Target companies page fills in: {source: {...}, questions: [...]}."""
    src = opt.get("source")
    out = {"label": opt.get("label"), "signal": opt.get("signal"), "why": opt.get("why"), "source": src,
           "questions": [q for q in opt.get("questions") or [] if q.get("question")][:3], "rule": opt.get("rule") or "any"}
    if src == "jobs":
        j = opt.get("jobs") or {}
        out["jobs"] = {"titles": j.get("titles") or [], "titles_not": j.get("titles_not") or [], "keywords": j.get("keywords") or [],
                       "location": j.get("location") or ["United States"], "industries": j.get("industries") or [], "days": j.get("days") or 30}
    elif src == "website":
        a = opt.get("aiark") or {}
        spec = {}
        out_ = {x.lower() for x in a.get("industries_not") or []}
        inc = [x for x in a.get("industries") or [] if x.lower() not in out_]  # never both included and left out
        if inc or a.get("industries_not"):
            spec["industry"] = {k: v for k, v in (("include", inc), ("exclude", a.get("industries_not"))) if v}
        if a.get("us_only"):
            spec["hq_location"] = {"include": [{"continent": "North America", "country": "United States"}]}
        if a.get("employee_presets"):
            spec["employees"] = {"presets": a["employee_presets"]}
        if a.get("revenue"):
            spec["revenue"] = a["revenue"]
        out["aiark"] = spec
    elif src == "discolike":
        d = opt.get("discolike") or {}
        out["discolike"] = {k: d.get(k) for k in ("domains", "icp_text", "phrases", "country", "employee_range", "categories")}
    return out


def recommend(client, campaign):
    """{needed, group, why, options: [prefill], ctx_at, campaign} or {"no_context": True}."""
    ctx = context(client)
    if not ctx:
        return {"no_context": True}
    raw = ask(client, campaign, ctx)
    opts = [prefill(o) for o in (raw.get("options") or [])[:3]]
    needed = bool(raw.get("needed")) and bool(opts) and opts[0]["source"] != "none"
    return {"needed": needed, "group": raw.get("group") or "", "why": raw.get("why") or "", "options": opts,
            "ctx_at": ctx.get("approved_at") or ctx.get("written_at"), "campaign": campaign or "", "at": time.time()}


def due(s):
    """True when the session's saved recommendation is missing or stale (the context was approved again, the campaign changed)."""
    ctx = context(s["client"])
    if not ctx:
        return False
    h = s.get("hint") or {}
    return h.get("ctx_at") != (ctx.get("approved_at") or ctx.get("written_at")) or h.get("campaign", "") != (s.get("campaign") or "")
