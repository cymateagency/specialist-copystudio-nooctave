"""Cymate Copy bridge: a local MCP server (stdio) behind the Copy Studio artifact.

The artifact's network is blocked and must never hold API keys, so everything that needs a key runs here:
  - the engine's own client list (lib/clients.py): any client, its website and, if given, its Smartlead key
  - Smartlead (the client's own key, when the CSM added it): campaigns, analytics and sequence copy, for the learnings
  - AI Ark: a few real leads to preview the copy on
No Octave: the client's context and research come from the Client context page (lib/research.py), and the copy is
static, filled per lead with {{first_name}}, {{company_name}}, {{title}} and {{city}} only (lib/merge.py).
No tool ever returns a key.
"""
import sys

PROTO_OUT = sys.stdout  # the MCP channel; everything else printed goes to stderr
sys.stdout = sys.stderr

import json, os, re, threading, time, traceback, uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]  # stages/3-copy/studio/bridge.py -> repo root
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
sys.path.insert(0, str(ROOT / "stages" / "2-lead-list"))
import common  # noqa: E402
from common import CONFIG, http, smartlead_key  # noqa: E402
import merge  # noqa: E402  (static copy: merge fields filled per lead)

SL = "https://server.smartlead.ai/api/v1"
VERSION = "1.0.0"


class ToolError(Exception):
    pass


def guard(fn, *a, **k):
    """common.py exits on missing keys or rows: turn that into a readable tool error."""
    try:
        return fn(*a, **k)
    except SystemExit as e:
        raise ToolError(str(e) or "stopped")


# ---------- Clients ----------

def list_clients(_):
    """Every client saved in this engine (any client: no Airtable)."""
    import clients
    cs = clients.list_()
    return {"clients": [c["name"] for c in cs], "details": cs}


# ---------- Smartlead ----------

def sl_get(key, path, params=None):
    q = "&".join(f"{k}={v}" for k, v in (params or {}).items() if v is not None)
    st, js = http("GET", f"{SL}{path}?api_key={key}" + (f"&{q}" if q else ""), timeout=60)
    time.sleep(0.25)  # Smartlead allows ~10 requests per 2 s
    if st != 200:
        msg = js if isinstance(js, str) else json.dumps(js)[:300]
        raise ToolError(f"Smartlead {path.split('?')[0]} returned HTTP {st}: {msg}".replace(key, "***"))
    return js


def check_client(args):
    client = (args.get("client") or "").strip()
    if not client:
        raise ToolError("client is required")
    out = {"client": client}
    try:
        k = guard(smartlead_key, client)
        out["smartlead_key"] = "saved for this client"
        try:
            camps = sl_get(k, "/campaigns/")
            out["smartlead_api"] = "ok"
            out["smartlead_campaigns"] = len(camps) if isinstance(camps, list) else None
        except ToolError as e:
            out["smartlead_api"] = str(e)
    except ToolError as e:
        out["smartlead_key"] = str(e)
    return out


TAG = re.compile(r"<[^>]+>")


def text_of(html):
    s = re.sub(r"<br\s*/?>|</div>|</p>", "\n", html or "", flags=re.I)
    s = TAG.sub("", s).replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def num(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def smartlead_learnings(args):
    """Campaign performance plus the copy of the best and worst campaigns, for Claude to turn into learnings.
    Smartlead's API has campaign-level numbers only, not per-variant performance."""
    client = (args.get("client") or "").strip()
    top = max(1, min(int(args.get("top") or 4), 8))
    scan = max(top, min(int(args.get("scan") or 25), 40))
    k = guard(smartlead_key, client)
    allc = [c for c in (sl_get(k, "/campaigns/") or []) if isinstance(c, dict)]
    camps = [c for c in allc if c.get("status") not in ("DRAFTED",)]
    camps.sort(key=lambda c: c.get("created_at") or "", reverse=True)
    rows = []
    for c in camps[:scan]:
        try:
            a = sl_get(k, f"/campaigns/{c['id']}/analytics")
        except ToolError:
            continue
        sent = num(a.get("sent_count") or a.get("unique_sent_count"))
        uniq = num(a.get("unique_sent_count")) or sent
        rep = num(a.get("reply_count"))
        pos = num((a.get("campaign_lead_stats") or {}).get("interested")) if isinstance(a.get("campaign_lead_stats"), dict) else 0
        rows.append({"id": c["id"], "name": c.get("name"), "status": c.get("status"), "created_at": (c.get("created_at") or "")[:10],
                     "sent": sent, "unique_leads_sent": uniq, "replies": rep, "positive": pos,
                     "bounced": num(a.get("bounce_count")), "opened": num(a.get("open_count")),
                     "reply_rate": round(100 * rep / uniq, 2) if uniq else 0.0,
                     "positive_rate": round(100 * pos / uniq, 2) if uniq else 0.0})
    ranked = sorted([r for r in rows if r["unique_leads_sent"] >= 100], key=lambda r: (r["positive_rate"], r["reply_rate"]), reverse=True)
    pick = ranked[:top] + [r for r in ranked[-2:] if r not in ranked[:top]]
    for r in pick:
        r["label"] = "best" if r in ranked[:top] else "worst"
        try:
            seqs = sl_get(k, f"/campaigns/{r['id']}/sequences")
        except ToolError as e:
            r["sequence_error"] = str(e)
            continue
        steps = []
        for s in sorted(seqs if isinstance(seqs, list) else [], key=lambda s: num(s.get("seq_number"))):
            variants = s.get("sequence_variants") or [{"subject": s.get("subject"), "email_body": s.get("email_body"), "variant_label": "A"}]
            steps.append({"step": num(s.get("seq_number")),
                          "delay_days": num((s.get("seq_delay_details") or {}).get("delay_in_days") or (s.get("seq_delay_details") or {}).get("delayInDays")),
                          "variants": [{"label": v.get("variant_label") or "", "subject": v.get("subject") or "",
                                        "body": text_of(v.get("email_body"))[:1500]} for v in variants[:4]]})
        r["sequence"] = steps
    msg = None
    if not camps:
        msg = f"{len(allc)} campaigns in this Smartlead account, all drafts: nothing has been sent yet, so there are no learnings."
    elif not ranked:
        msg = "No campaign has 100+ leads sent yet, so rates are too early to trust. Copy is still shown for reference."
        pick = sorted(rows, key=lambda r: r["unique_leads_sent"], reverse=True)[:top]
        for r in pick:
            r["label"] = "early"
            try:
                r["sequence"] = [{"step": num(s.get("seq_number")), "variants": [{"label": v.get("variant_label") or "", "subject": v.get("subject") or "",
                                  "body": text_of(v.get("email_body"))[:1500]} for v in (s.get("sequence_variants") or [{"subject": s.get("subject"), "email_body": s.get("email_body")}])[:4]]}
                                 for s in sl_get(k, f"/campaigns/{r['id']}/sequences") or []]
            except ToolError as e:
                r["sequence_error"] = str(e)
    return {"client": client, "message": msg, "campaigns_total": len(allc), "drafts_skipped": len(allc) - len(camps),
            "campaigns_scanned": len(rows), "campaigns_with_100_plus_sent": len(ranked),
            "performance": sorted(rows, key=lambda r: r["unique_leads_sent"], reverse=True),
            "copy_of_best_and_worst": pick,
            "note": "Rates are per unique lead sent. Smartlead's API gives campaign-level numbers only, never per-variant results."}


# ---------- Static copy on real leads (no AI) ----------

def preview_leads(args):
    """The approved emails filled in for real leads: variants [{tag, subject, email1}], leads [...] ->
    {results: {lead email or company: {tag: {subject, body, flags}}}, unknown_fields}. No AI, no credits."""
    variants = [v for v in (args.get("variants") or []) if v.get("email1")]
    leads = args.get("leads") or []
    if not variants or not leads:
        raise ToolError("the approved emails and at least one lead are required")
    bad = sorted({t for v in variants for t in merge.unknown((v.get("subject") or "") + "\n" + v["email1"])})
    out = {}
    for lead in leads[:20]:
        key = lead.get("email") or lead.get("company") or lead.get("first") or "lead"
        out[key] = {}
        for v in variants:
            subj, m1 = merge.render(v.get("subject") or "", lead)
            body, m2 = merge.render(v["email1"], lead)
            miss = sorted(set(m1 + m2))
            out[key][v["tag"]] = {"subject": subj, "body": body, "confidence": "static", "fact_used": "", "source_url": "",
                                  "hard_fails": [f"{{{{{t}}}}} isn't an allowed merge field" for t in bad],
                                  "flags": [f"no {k}: fallback used" for k in miss if k in merge.ALLOWED]}
    return {"results": out, "unknown_fields": bad}


# ---------- What we hold on the client (no Airtable) ----------

def onboarding_context(args):
    """The client as saved in this engine: name, website and the CSM's notes. The onboarding form, calls and research
    live on the Client context page (context/<client>, research/<client>), which Copy Studio reads directly."""
    import clients
    client = (args.get("client") or "").strip()
    c = clients.get(client) or {}
    return {"client": client, "form": None, "transcripts": [], "website": c.get("website") or "", "notes": c.get("notes") or None,
            "known": bool(c)}


def sample_leads(args):
    """Real prospects from the client's Smartlead campaigns, to test copy on when the pipeline has no verified list."""
    client = (args.get("client") or "").strip()
    n = max(1, min(int(args.get("n") or 6), 15))
    k = guard(smartlead_key, client)
    camps = [c for c in (sl_get(k, "/campaigns/") or []) if isinstance(c, dict)]
    camps.sort(key=lambda c: ({"ACTIVE": 0, "PAUSED": 1, "COMPLETED": 2}.get(c.get("status"), 3), -(num(c.get("id")))))
    out = []
    for c in camps[:6]:
        try:
            js = sl_get(k, f"/campaigns/{c['id']}/leads", {"limit": 40, "offset": 0})
        except ToolError:
            continue
        for row in (js.get("data") if isinstance(js, dict) else js) or []:
            l = row.get("lead") or row
            cf = l.get("custom_fields") or {}
            title = cf.get("title") or cf.get("Title") or cf.get("job_title") or cf.get("Job Title") or l.get("title") or ""
            site = (l.get("website") or l.get("company_url") or "").lower().replace("https://", "").replace("http://", "").replace("www.", "").split("/")[0]
            dom = site or (l.get("email") or "").split("@")[-1]
            if not (l.get("first_name") and l.get("company_name") and dom):
                continue
            out.append({"first": l.get("first_name"), "last": l.get("last_name") or "", "title": title, "company": l.get("company_name"),
                        "domain": dom, "linkedin": l.get("linkedin_profile") or "", "from_campaign": c.get("name")})
            if len(out) >= n:
                return {"client": client, "leads": out}
    return {"client": client, "leads": out, "message": None if out else "No leads with a name, company and domain in this client's Smartlead campaigns."}


def _run_slug(s):
    return (s or "").strip().lower().replace(" ", "-")


def pipeline_run(args):
    """What the pipeline already decided for this client, from runs/<client>/<campaign>/:
    stage 1 (client_context.md, icp_brief.md, chosen group + offer), stage 2 (verified leads),
    stage 3 (campaign_spec.json). Newest campaign first unless one is named."""
    client = (args.get("client") or "").strip()
    base = ROOT / "runs" / _run_slug(client)
    if not base.is_dir():
        return {"client": client, "campaigns": [], "message": f"No pipeline run for {client} on this laptop (runs/{_run_slug(client)}/)."}
    camps = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda d: d.stat().st_mtime, reverse=True)
    want = _run_slug(args.get("campaign") or "")
    d = next((c for c in camps if c.name == want), camps[0] if camps else None)
    if not d:
        return {"client": client, "campaigns": []}
    rd = lambda n, cap=20000: (d / n).read_text(encoding="utf-8")[:cap] if (d / n).exists() else None
    state = json.loads(rd("state.json") or "{}")
    spec = json.loads(rd("campaign_spec.json") or "null")
    leads = []
    if (d / "verified.jsonl").exists():
        for row in common.read_jsonl(d / "verified.jsonl")[: int(args.get("leads") or 8)]:
            leads.append({k: row.get(k) for k in ("first", "last", "title", "company", "domain", "linkedin", "email", "segment") if row.get(k)})
    return {"client": client, "campaigns": [c.name for c in camps], "campaign": d.name,
            "onboarding": (state.get("stages") or {}).get("onboarding"),
            "client_context_md": rd("client_context.md"), "icp_brief_md": rd("icp_brief.md"),
            "campaign_spec": spec, "verified_leads": leads}


def copy_rules(_):
    ref = ROOT / "stages" / "3-copy" / "reference"
    rd = lambda n: (ref / n).read_text(encoding="utf-8") if (ref / n).exists() else ""
    return {"writing_rules_md": rd("writing-rules.md"), "phrase_library_md": rd("phrase-library.md"),
            "frameworks_md": rd("frameworks.md"), "merge_fields": list(merge.ALLOWED)}


# ---------- AI Ark: a few fresh leads that match the campaign, with verified emails ----------

ARK = "https://api.ai-ark.com/api/developer-portal/v1"
import os  # noqa: E402


def _ark_keys():
    """Airtable's AI Ark key first (the one the list builder uses, kept current), then the env var as a fallback."""
    keys = []
    try:
        keys.append(common.tool_key("aiark"))
    except (SystemExit, Exception):
        pass
    env = os.environ.get("AI_ARK_API_KEY")
    if env and env not in keys:
        keys.append(env)
    if not keys:
        raise ToolError("No AI Ark key: add it to the Cymate row in Airtable (aiark).")
    return keys


def _ark_headers():
    return {"X-TOKEN": _ark_keys()[0]}


def find_leads(args):
    """Search AI Ark with a list spec (the stage 2 format: titles, seniority, person_location, employees, industry,
    company_keywords), then export people one at a time (verified email, ~1 AI Ark credit each) until n have an email.
    If the search is empty it drops industry, then company size, then keywords, and says what it relaxed."""
    import aiark_payload
    spec = dict(args.get("spec") or {})
    n = max(1, min(int(args.get("n") or 3), 5))
    exclude = {d.lower() for d in (args.get("exclude_domains") or [])}
    relaxed, H = [], _ark_headers()
    for drop in (None, "industry", "employees", "company_keywords"):
        if drop:
            if not spec.get(drop):
                continue
            spec.pop(drop); relaxed.append(drop)
        _, body, _ = aiark_payload.build(spec)
        body.update({"page": 0, "size": 40})
        st, js = http("POST", f"{ARK}/people", body, H)
        if st == 401:  # a stale key: try the other one before giving up
            for k in _ark_keys()[1:]:
                st, js = http("POST", f"{ARK}/people", body, {"X-TOKEN": k})
                if st != 401:
                    H = {"X-TOKEN": k}
                    break
        if st == 401:
            raise ToolError("AI Ark said the key is not authorized. Update the AI Ark key on the Cymate row in Airtable.")
        if st != 200:
            raise ToolError(f"AI Ark search error {st}: {str(js)[:300]}")
        if js.get("totalElements"):
            break
    else:
        return {"leads": [], "total": 0, "relaxed": relaxed, "message": "AI Ark found no one for this search, even with the filters relaxed."}
    leads, tried, seen_co = [], 0, set()
    for p in js.get("content", []):
        if len(leads) >= n or tried >= n + 7:
            break
        co = p.get("company") or {}
        dom = ((co.get("link") or {}).get("domain") or "").lower()
        if not (p.get("link") or {}).get("linkedin") or dom in exclude or dom in seen_co:
            continue  # one lead per company, so the test shows three different companies
        tried += 1
        st2, full = http("POST", f"{ARK}/people/export/single", {"id": p.get("id")}, H)
        if st2 != 200 or not isinstance(full, dict):
            continue
        e = ((full.get("email") or {}).get("output") or [{}])[0]
        if not e.get("address") or str(e.get("status", "")).upper() not in ("VALID", "DELIVERABLE", "OK", ""):
            continue
        pr, cs = full.get("profile") or {}, (co.get("summary") or {})
        seen_co.add(dom)
        leads.append({"first": pr.get("first_name"), "last": pr.get("last_name"), "title": pr.get("title"),
                      "company": cs.get("name"), "domain": dom, "linkedin": (full.get("link") or p.get("link") or {}).get("linkedin"),
                      "email": e.get("address"), "email_status": e.get("status"), "industry": cs.get("industry"),
                      "staff": (cs.get("staff") or {}).get("total"), "location": (full.get("location") or {}).get("default")})
    return {"leads": leads, "total": js.get("totalElements"), "relaxed": relaxed, "exports_tried": tried,
            "aiark_credits": tried, "message": None if leads else "AI Ark found people, but none had a verified email in the first tries."}


# ---------- MCP plumbing ----------

S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}
LEAD = {"type": "object", "properties": {k: {"type": "string"} for k in ("first", "last", "title", "company", "domain", "linkedin", "email", "segment")}}
TOOLS = {
    "list_clients": (list_clients, "Every client saved in this engine (name, website, whether a Smartlead key is saved). No keys.", S({}), True),
    "check_client": (check_client, "For one client: is a Smartlead key saved and does it work. Never returns a key.",
                     S({"client": {"type": "string"}}, ["client"]), True),
    "smartlead_learnings": (smartlead_learnings, "The client's Smartlead campaign performance (per unique lead) and the sequence copy of its best and worst campaigns, using the client's own key from Airtable.",
                            S({"client": {"type": "string"}, "top": {"type": "integer"}, "scan": {"type": "integer"}}, ["client"]), True),
    "onboarding_context": (onboarding_context, "The client as saved in this engine: website and notes. No secrets.",
                           S({"client": {"type": "string"}, "transcripts": {"type": "integer"}}, ["client"]), True),
    "sample_leads": (sample_leads, "Real prospects (name, title, company, domain) from the client's Smartlead campaigns, for test copy when there is no verified list.",
                     S({"client": {"type": "string"}, "n": {"type": "integer"}}, ["client"]), True),
    "pipeline_run": (pipeline_run, "The pipeline's saved work for the client on this laptop: stage 1 client_context.md, icp_brief.md and the chosen group + offer, stage 2 verified leads, stage 3 campaign_spec.json.",
                     S({"client": {"type": "string"}, "campaign": {"type": "string"}, "leads": {"type": "integer"}}, ["client"]), True),
    "find_leads": (find_leads, "Find a few fresh leads in AI Ark that match a list spec, with verified emails (about 1 AI Ark credit per export).",
                   S({"spec": {"type": "object"}, "n": {"type": "integer"}, "exclude_domains": {"type": "array", "items": {"type": "string"}}}, ["spec"]), False),
    "copy_rules": (copy_rules, "Cymate writing rules, phrase library and the allowed merge fields.", S({}), True),
    "preview_leads": (preview_leads, "The approved emails filled in for real leads (static copy, merge fields only). No AI, no credits.",
                      S({"variants": {"type": "array"}, "leads": {"type": "array"}}, ["variants", "leads"]), True),
}


def send(msg):
    PROTO_OUT.buffer.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
    PROTO_OUT.buffer.flush()


def handle(req):
    m, rid = req.get("method"), req.get("id")
    if m == "initialize":
        return {"protocolVersion": (req.get("params") or {}).get("protocolVersion") or "2024-11-05",
                "capabilities": {"tools": {}}, "serverInfo": {"name": "cymate_copy", "version": VERSION}}
    if m == "ping":
        return {}
    if m == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": s, "annotations": {"readOnlyHint": ro}}
                          for n, (_, d, s, ro) in TOOLS.items()]}
    if m == "tools/call":
        p = req.get("params") or {}
        t = TOOLS.get(p.get("name"))
        if not t:
            raise ValueError(f"unknown tool {p.get('name')}")
        try:
            res = t[0](p.get("arguments") or {})
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}], "structuredContent": res}
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    if rid is None:
        return None  # notifications
    raise LookupError(m)


def serve():
    lock = threading.Lock()

    def one(req):
        try:
            res = handle(req)
            if req.get("id") is not None:
                with lock:
                    send({"jsonrpc": "2.0", "id": req["id"], "result": res})
        except LookupError as e:
            with lock:
                send({"jsonrpc": "2.0", "id": req.get("id"), "error": {"code": -32601, "message": f"method not found: {e}"}})
        except Exception as e:  # noqa: BLE001
            with lock:
                send({"jsonrpc": "2.0", "id": req.get("id"), "error": {"code": -32603, "message": str(e)}})

    calls = ThreadPoolExecutor(6)  # a slow Smartlead read never blocks a job poll
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if req.get("method") in ("initialize", "tools/list", "ping") or req.get("id") is None:
            one(req)
        else:
            calls.submit(one, req)


if __name__ == "__main__":
    serve()
