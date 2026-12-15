"""Copy terminal for Claude Code: Copy Studio's copy step without the website and without the Anthropic API.

The CSM talks to Claude Code; Claude Code does all the writing on the CSM's own Claude plan and runs these commands for
the data and the checks. Every command prints JSON. They use the same code and the same team database as the website
(https://cymate-engine-no-octave.vercel.app), so copy saved here opens in Copy Studio there, and the other way round.
No Octave, and nothing here ever calls the Anthropic API.

  python scripts/terminal.py clients
  python scripts/terminal.py context "<client>" [--campaign NAME]   what we know: client, context, research, Smartlead, saved copy
  python scripts/terminal.py lint    <copy.json>                      Copy Studio's checks (two short emails, no Medium)
  python scripts/terminal.py example <copy.json> [--another] [--lead JSON]   the copy as one real lead gets it
  python scripts/terminal.py save    <copy.json> --who NAME           save the approved copy for the team (Copy Studio's record)
  python scripts/terminal.py doc     "<client>" --campaign NAME [--draft N]   opens the client copy: Copy as Markdown
  python scripts/terminal.py show    "<client>" [--campaign NAME]     the saved copy

The only key is the team database link (DATABASE_URL, in .env.copystudio). No Airtable token, no Anthropic key, no
Octave. No command prints a key."""
import argparse, json, os, re, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in ("lib", "stages/3-copy", "stages/2-lead-list", "stages/3-copy/studio"):
    sys.path.insert(0, str(ROOT / p))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass
OUT = sys.stdout

KEYS = ("DATABASE_URL",)  # the only key: no Airtable, no Anthropic, no Octave
SITE = "https://cymate-engine-no-octave.vercel.app"
LEGACY = "Earlier copy (no campaign name)"


def load_keys():
    """The team database link from .env.copystudio or .env.keys (never printed). Nothing else: no Airtable token (clients
    and their Smartlead keys live in the engine's own database) and never the Anthropic key (Claude Code writes everything
    on the CSM's Claude plan)."""
    os.environ["GTM_NO_API"] = "1"
    os.environ.pop("ANTHROPIC_API_KEY", None)
    for f in (ROOT / ".env.copystudio", ROOT / ".env.keys"):
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.+?)\s*$", line)
            v = m[2].strip('"').strip("'") if m else ""
            if m and m[1] in KEYS and v and v != "[SENSITIVE]" and not os.environ.get(m[1]):
                os.environ[m[1]] = v


def emit(obj):
    OUT.write(json.dumps(obj, ensure_ascii=False, indent=1, default=str) + "\n")
    OUT.flush()


def fail(msg, code=1):
    emit({"error": msg})
    sys.exit(code)


def slug(s):
    """The same slug Copy Studio uses (public/copy.html: slug; lib/store.py: studio_slug)."""
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80] or "untitled"


def studio_path(client, campaign):
    """studios/<client>--<campaign>, as Copy Studio's studioKey(); no name: the client's old untitled copy."""
    if not campaign or campaign == LEGACY:
        return "studios/" + slug(client)
    return f"studios/{slug(client)[:40]}--{slug(campaign)[:37]}"


def index_path(client):
    return f"studios/{slug(client)[:40]}---index"


def bridge():
    import bridge as b  # it points stdout at stderr for its MCP channel; this CLI prints JSON on the real stdout
    sys.stdout = sys.__stdout__
    return b


def read_json(arg):
    """A JSON string, @file or a file path."""
    if arg is None:
        return {}
    p = Path(arg[1:] if arg.startswith("@") else arg)
    text = p.read_text(encoding="utf-8") if (arg.startswith("@") or (len(arg) < 260 and p.suffix == ".json" and p.exists())) else arg
    return json.loads(text)


def rules_version():
    m = re.search(r'const RULES_VERSION = "([^"]+)"', (ROOT / "public" / "copy.html").read_text(encoding="utf-8"))
    return m[1] if m else ""


def _trim(x, n):
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + " ...(cut)"


def campaigns(client):
    import store
    d = (store.get_doc(index_path(client)) or {}).get("data") or {}
    out = [c for c in d.get("campaigns") or [] if c]
    if ((store.get_doc("studios/" + slug(client)) or {}).get("data") or {}).get("variants"):
        out.append(LEGACY)
    return out


# ---------- clients and context ----------

def cmd_clients(a):
    emit(bridge().list_clients({}))


def cmd_context(a):
    """Everything the copy is written from: the client (website, notes, saved checklist), the approved client context and
    research from the Client context page, the client's Smartlead results, and the copy saved for this campaign."""
    import store, clients
    b, client = bridge(), a.client
    out = {"client": client, "db": store.status()}
    c = clients.get(client)
    out["client_record"] = c or {"message": f"{client} isn't saved in this engine yet. Copy still saves; add the client on the website's Client page to keep its checklist and Smartlead key."}
    ctx = (store.get_doc("context/" + slug(client)) or {}).get("data") or None
    if ctx:
        ctx = {k: (_trim(v, 8000) if isinstance(v, str) else v) for k, v in ctx.items() if k in ("context_md", "status", "approved_at", "approved_by", "notes")}
    out["client_context"] = ctx
    res = (store.get_doc("research/" + slug(client)) or {}).get("data") or None
    out["research"] = _trim(res, 8000) if res else None
    try:
        sl = b.smartlead_learnings({"client": client, "top": 3, "scan": 30})
        if isinstance(sl.get("performance"), list):
            sl["performance"] = sl["performance"][:12]
        for x in sl.get("copy_of_best_and_worst") or []:
            if isinstance(x, dict) and isinstance(x.get("sequence"), list):
                x["sequence"] = [{**s, "variants": [{**v, "body": _trim(v.get("body") or "", 900)} for v in (s.get("variants") or [])[:2]]}
                                 for s in x["sequence"][:3] if isinstance(s, dict)]
        out["smartlead"] = sl
    except Exception as e:  # noqa: BLE001 - no Smartlead key is normal: the copy is still written
        out["smartlead"] = {"error": str(e)}
    out["saved_checklist"] = (c or {}).get("checklist") or None
    out["campaigns"] = campaigns(client)
    out["saved_copy"] = _copy_summary(client, a.campaign) if a.campaign else None
    emit(out)


# ---------- copy ----------

def _studio(client, campaign):
    import store
    return ((store.get_doc(studio_path(client, campaign)) or {}).get("data")) or {}


def _copy_summary(client, campaign):
    d = _studio(client, campaign)
    em = []
    for v in d.get("variants") or []:
        if v.get("id") == "M" or v.get("tag") == "MEDIUM":
            continue
        x = (v.get("versions") or [{}])[v.get("current") or 0] or {}
        if x.get("email1"):
            em.append({"tag": v.get("tag"), "subject": x.get("subject"), "subject_alts": x.get("subject_alts") or [], "body": x["email1"],
                       "version": (v.get("current") or 0) + 1, "by": x.get("by")})
    fu = d.get("fu") or {}
    fus = ((fu.get("versions") or [{}])[fu.get("current") or 0] or {}).get("followups") or []
    if not em:
        return None
    return {"campaign": d.get("campaign") or campaign, "brief": d.get("ask") or (d.get("plan") or {}).get("brief"), "emails": em, "followups": fus,
            "prefs": d.get("prefs") or [], "checklist": d.get("ck") or {}, "rules_version": d.get("rulesVer"), "current_rules": rules_version()}


def cmd_lint(a):
    import copylint
    emit(copylint.lint(read_json(a.file)))


def cmd_save(a):
    """Write the copy into Copy Studio's record for this client and campaign (studios/<client>--<campaign>) as a new
    version of Short A, Short B and the follow ups; add the campaign to the client's list; save the checklist on the
    client (new campaigns start from it). The website opens it in Copy Studio exactly as if it had been written there."""
    import copylint, store, clients
    copy = read_json(a.file)
    client, campaign = (copy.get("client") or "").strip(), (copy.get("campaign") or "").strip()
    if not client or not campaign:
        fail("the copy file needs \"client\" and \"campaign\" (the campaign name: Copy Studio keeps one copy per campaign)")
    r = copylint.lint(copy)
    if not r["ok"]:
        emit({"saved": False, "why": "fix these first", "blocking": r["blocking"]})
        sys.exit(1)
    path = studio_path(client, campaign)
    d = _studio(client, campaign) or {"client": client, "ctx": None, "variants": [], "fu": {"versions": [], "current": 0},
                                      "leads": [], "tests": [], "chat": [], "prefs": [], "doc": None}
    now = int(time.time() * 1000)
    who, note = a.who, a.note or "Claude Code terminal"
    ck = {k: str((copy.get("checklist") or {}).get(k) or "").strip() for k in ("pain", "outcome", "what_we_do", "case_study")}
    n_fu = len(copy["followups"])
    ck["followups"] = str(n_fu)
    brief = (copy.get("brief") or "").strip() or d.get("ask") or campaign
    pains = copy.get("pains") or [ck["pain"], ck["pain"]]  # the problem each Email 1 tests (Short A, Short B)
    d.update(client=client, campaign=campaign, ask=brief, ckOkFor=brief, ck=ck, fuN=n_fu, rulesVer=rules_version(), updated=now)
    d["plan"] = {**(d.get("plan") or {}), "brief": brief, "angle": (d.get("plan") or {}).get("angle") or ck["pain"],
                 "core": {"what_we_do": ck["what_we_do"], "case_study": ck["case_study"], "outcome": ck["outcome"]},
                 "problems": [{"for": t, "problem": pains[i] if i < len(pains) else ck["pain"], "outcome": ck["outcome"]} for i, t in enumerate(copylint.TAGS)]}
    by_tag = {str(e.get("tag")).upper(): e for e in copy.get("emails") or []}
    keep = []
    for vid, tag in (("A", "SHORT A"), ("B", "SHORT B")):
        e = by_tag[tag]
        v = next((x for x in d.get("variants") or [] if x.get("id") == vid), None) or {"id": vid, "tag": tag, "len": "SHORT", "versions": [], "current": 0}
        v["versions"] = (v.get("versions") or [])[-11:] + [{"subject": e.get("subject") or "", "subject_alts": e.get("subject_alts") or [],
                                                            "email1": e["body"], "note": note, "personalization": None, "review": None,
                                                            "by": "Claude Code", "who": who, "at": now}]
        v["current"] = len(v["versions"]) - 1
        keep.append(v)
    d["variants"] = keep  # Short A and Short B only
    fu = d.get("fu") or {"versions": [], "current": 0}
    fu["versions"] = (fu.get("versions") or [])[-11:] + [{"followups": [{"delay_days": int(f.get("delay_days") or 3), "body": f["body"]} for f in copy["followups"]],
                                                         "by": "Claude Code", "note": note, "review": None, "at": now}]
    fu["current"] = len(fu["versions"]) - 1
    d["fu"] = fu
    if copy.get("example"):
        d["example"] = copy["example"]  # the real lead the CSM read the copy on: the client doc shows it
    if copy.get("prefs"):
        d["prefs"] = list(dict.fromkeys((d.get("prefs") or []) + list(copy["prefs"])))
    store.set_doc(path, d, who)
    idx = (store.get_doc(index_path(client)) or {}).get("data") or {}
    camps = [c for c in idx.get("campaigns") or [] if c]
    if not any(c.lower() == campaign.lower() for c in camps):
        store.set_doc(index_path(client), {"client": client, "campaigns": camps + [campaign]}, who)
    if clients.get(client):  # new campaigns for this client start from this checklist (never creates a client)
        clients.save(client, who=who, checklist=ck)
    from urllib.parse import quote
    emit({"saved": True, "client": client, "campaign": campaign, "record": path, "db": store.status(),
          "versions": {v["tag"]: v["current"] + 1 for v in keep}, "followups": n_fu,
          "open_in_copy_studio": f"{SITE}/copy.html?client={quote(client)}&campaign={quote(campaign)}"})


def _sample_lead(client, skip):
    leads = (bridge().sample_leads({"client": client, "n": 8}) or {}).get("leads") or []
    leads = [l for l in leads if l.get("first") and l.get("company") and l.get("company") not in skip]
    return next((l for l in leads if l.get("title")), leads[0] if leads else None)


def cmd_example(a):
    """One real lead, so the CSM reads the copy as a real person gets it: a real prospect from the client's own Smartlead
    campaigns (free), or --lead '{"first","last","title","company","location"}'. Merge fields filled exactly as the
    per-lead run fills them (lib/merge.py). Saved into the copy file as "example"."""
    import merge
    copy = read_json(a.file)
    client = (copy.get("client") or "").strip()
    if not client or not copy.get("emails"):
        fail("the copy file needs \"client\" and \"emails\"")
    path = None if a.file.lstrip().startswith("{") else Path(a.file[1:] if a.file.startswith("@") else a.file)
    old = (copy.get("example") or {}).get("lead") or {}
    if a.lead:
        lead = read_json(a.lead)
    elif old and not a.another:
        lead = old
    else:
        try:
            lead = _sample_lead(client, {old.get("company")} if a.another else set())
        except Exception as e:  # noqa: BLE001
            fail(f"No real lead from Smartlead ({e}). Ask the CSM for one real prospect and pass --lead "
                 "'{\"first\": \"...\", \"last\": \"...\", \"title\": \"...\", \"company\": \"...\", \"location\": \"...\"}'.")
        if not lead:
            fail("No real lead in this client's Smartlead campaigns. Ask the CSM for one real prospect and pass --lead '{...}'.")
    lead = {k: lead.get(k) for k in ("first", "last", "title", "company", "domain", "location", "city") if lead.get(k)}
    if lead.get("first"):
        lead["first"] = merge.values(lead)["first_name"]  # "jeff" -> "Jeff", as the per-lead run fills it
    emails, missing = {}, set()
    for e in copy["emails"]:
        subj, m1 = merge.render(e.get("subject") or "", lead)
        body, m2 = merge.render(e["body"], lead)
        missing.update(m1 + m2)
        emails[e["tag"]] = {"subject": subj, "body": body}
    fus = []
    for f in copy.get("followups") or []:
        t, m = merge.render(f.get("body") or "", lead)
        missing.update(m)
        fus.append(t)
    copy["example"] = {"lead": lead, "emails": emails}
    if path:
        path.write_text(json.dumps(copy, ensure_ascii=False, indent=1), encoding="utf-8")
    emit({"lead": lead, "emails": emails, "followups": fus, "fell_back": sorted(missing),
          "show_it": "Say who it is, then show each email exactly as this person gets it (subject, then body), then the follow ups."})


def cmd_doc(a):
    """The client copy from the saved copy and its real-lead example, opened in the browser with Copy as Markdown and
    Copy formatted (pastes straight into a Google Doc)."""
    import clientdoc
    d = _studio(a.client, a.campaign)
    s = _copy_summary(a.client, a.campaign)
    if not s:
        fail(f"No saved copy for {a.client} / {a.campaign} yet: save it first.")
    bl = clientdoc.blocks(a.client, a.campaign, d.get("ck") or {}, s["emails"], s["followups"], d.get("example"))
    name = clientdoc.title(a.client, a.draft)
    out_dir = Path(os.environ["GTM_DOC_DIR"]) if os.environ.get("GTM_DOC_DIR") else ROOT / "runs" / "docs"
    out_dir.mkdir(parents=True, exist_ok=True)
    f = out_dir / (re.sub(r"[^A-Za-z0-9_ .-]+", "", name) + ".html")
    f.write_text(clientdoc.to_page(bl, name), encoding="utf-8")
    if not a.no_open:
        import webbrowser
        webbrowser.open(f.resolve().as_uri())
    emit({"opened": str(f), "title": name, "markdown": clientdoc.to_markdown(bl),
          "tell_the_csm": "The copy is open in your browser. Click Copy as Markdown (or Copy formatted) and paste it into a Google Doc named " + name + "."})


def cmd_show(a):
    if not a.campaign:
        emit({"client": a.client, "campaigns": campaigns(a.client), "message": "Pass --campaign with one of these."})
        return
    emit(_copy_summary(a.client, a.campaign) or {"client": a.client, "campaign": a.campaign, "saved_copy": None})


def main(argv=None):
    load_keys()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("clients").set_defaults(fn=cmd_clients)
    x = sp.add_parser("context"); x.add_argument("client"); x.add_argument("--campaign"); x.set_defaults(fn=cmd_context)
    x = sp.add_parser("lint"); x.add_argument("file"); x.set_defaults(fn=cmd_lint)
    x = sp.add_parser("save"); x.add_argument("file"); x.add_argument("--who", required=True); x.add_argument("--note"); x.set_defaults(fn=cmd_save)
    x = sp.add_parser("show"); x.add_argument("client"); x.add_argument("--campaign"); x.set_defaults(fn=cmd_show)
    x = sp.add_parser("example"); x.add_argument("file"); x.add_argument("--another", action="store_true"); x.add_argument("--lead")
    x.set_defaults(fn=cmd_example)
    x = sp.add_parser("doc"); x.add_argument("client"); x.add_argument("--campaign", required=True); x.add_argument("--draft", type=int, default=1)
    x.add_argument("--no-open", action="store_true"); x.set_defaults(fn=cmd_doc)
    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - one JSON error line, never a traceback with secrets in it
        fail(f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
