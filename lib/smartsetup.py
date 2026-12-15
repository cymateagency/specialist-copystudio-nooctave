"""The Smartlead campaign, built to the Campaign Setup SOP, as a background job (lib/jobs.py). Always left as a DRAFT.

A Python port of Jairo's campaign-builder skill (scripts/lib/*.mjs): the same SOP constants, payloads, goal subsequence,
400-lead batches, resume after any stop, and checklist.

  plan      read the mailboxes (the client's Smartlead mailboxes tagged "Main Batch" by default, or the ones of a live
            campaign), the subsequence to copy, build every payload, run the checklist (nothing is created)
  waiting   the CSM reads the plan and presses "Build in Smartlead"
  build     create, schedule, settings, sequence, mailboxes, subsequence, leads (each step saved, so a re-run resumes)
  qa        the checklist again against the live campaign
  done      campaign and subsequence ids, upload totals, and the manual handoff steps

Email 1: each lead's own email ({{Email_A}} / {{Email_B}} / {{Email_M}} with {{Subject_*}}, one Smartlead variant each),
then the full signature. Follow ups: Copy Studio's follow ups, never the full signature: the last line of the message,
then "- %sender-firstname%" (Campaign Setup SOP, "Follow-Up Signature").
"""
import html, json, random, re, time, urllib.error, urllib.parse, urllib.request
from datetime import date, timedelta

import store

BASE = "https://server.smartlead.ai/api/v1"
MAILBOX_TAG = "Main Batch"   # the team tags the mailboxes a client's campaigns send from
TYPES = ["ColdOutreach", "Podcast", "Signups", "Form", "Partnership", "Webinar", "Referral"]
TIMEZONE, DAYS = "America/Los_Angeles", [1, 2, 3, 4, 5]
START_HOUR, START_MINUTES, END_RANGE, DEFAULT_END = 8, (0, 30), (15, 18), "16:00"
MIN_GAP, MIN_PER_DAY, FOLLOW_UP_PCT, MIN_FU_DELAY, BATCH = 31, 444, 30, 2, 400
STANDARD = {"first_name", "last_name", "email", "phone_number", "company_name", "website", "location", "linkedin_profile", "company_url"}
LINK_RE = re.compile(r"https?://|www\.|<a\s|(?<![\w-])(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|co|us|app|dev|tech|info|biz|me)(?![\w-])", re.I)
PASS, FAIL, WARN, MANUAL = "pass", "fail", "warn", "manual"
NO_LINK_DOT = "․"


class SetupError(Exception):
    pass


def campaign_settings():
    return {"track_settings": ["DONT_EMAIL_OPEN", "DONT_LINK_CLICK"], "stop_lead_settings": "REPLY_TO_AN_EMAIL",
            "send_as_plain_text": True, "force_plain_text": True, "follow_up_percentage": FOLLOW_UP_PCT,
            "enable_ai_esp_matching": True, "auto_pause_domain_leads_on_reply": False, "add_unsubscribe_tag": False,
            "unsubscribe_text": "", "ai_categorisation_options": [1, 3, 6], "bounce_autopause_threshold": "4",
            "out_of_office_detection_settings": {"ignoreOOOasReply": False, "autoCategorizeOOO": True,
                                                 "autoReactivateOOO": False, "reactivateOOOwithDelay": None}}


# ---------- Smartlead client (key never in an error) ----------

class SL:
    def __init__(self, key):
        self.key = (key or "").strip()
        if not self.key:
            raise SetupError("Smartlead API key is empty: add it on the Client page")

    def _mask(self, s):
        return re.sub(r"api_key=[^&\s\"']+", "api_key=***", str(s).replace(self.key, "***"))

    def req(self, method, path, body=None, params=None):
        qs = urllib.parse.urlencode({**(params or {}), "api_key": self.key})
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(6):
            r = urllib.request.Request(f"{BASE}{path}?{qs}", data=data, method=method,
                                       headers={"Accept": "application/json", **({"Content-Type": "application/json"} if data else {})})
            try:
                with urllib.request.urlopen(r, timeout=90) as resp:
                    text = resp.read().decode("utf-8", "replace")
                    break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    raise SetupError(f"Smartlead rejected the API key on {method} {path}")
                if e.code == 429 or e.code >= 500:
                    if attempt == 5:
                        raise SetupError(f"{method} {path} failed after retries (HTTP {e.code})")
                    time.sleep(min(2 ** attempt, 30)); continue
                raise SetupError(self._mask(f"{method} {path} -> HTTP {e.code}: {e.read()[:400].decode('utf-8', 'replace')}"))
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == 5:
                    raise SetupError(self._mask(f"{method} {path} network error: {e}"))
                time.sleep(min(2 ** attempt, 30))
        t = text.strip()
        if re.search(r"invalid api key", t[:200], re.I):
            raise SetupError(f"Smartlead rejected the API key on {method} {path}")
        try:
            return json.loads(t) if t[:1] in "[{" else t
        except json.JSONDecodeError:
            return t

    def get(self, path, params=None):
        return self.req("GET", path, params=params)

    def post(self, path, body):
        return self.req("POST", path, body)


def client_sl(client):
    import common
    try:
        return SL(common.smartlead_key(client))
    except SystemExit as e:
        raise SetupError(str(e))


SL_FOR = client_sl  # replaceable in tests


# ---------- copy ----------

def no_links(text):
    import emailrun
    return emailrun.no_links(text)


def text_html(text):
    text = no_links(text or "").replace("\r\n", "\n").replace(" ", " ").strip()
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    return "<br>".join("".join(f"<div>{html.escape(re.sub(r'[ \t]+', ' ', ln).strip(), quote=False)}</div>"
                               for ln in p.split("\n") if ln.strip()) for p in paras)


def _html_no_links(h):
    """no_links on the text of an HTML body only, never inside tags or attributes."""
    return re.sub(r">([^<]+)<", lambda m: ">" + no_links(m.group(1)) + "<", f">{h or ''}<")[1:-1]


def html_text(body):
    s = re.sub(r"</div>", "\n", str(body or ""), flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def signature_html(sig):
    spin = lambda xs: xs[0] if len(xs) == 1 else "{" + "|".join(xs) + "}"
    closers = [c.strip() for c in sig.get("closers") or [] if c.strip()]
    titles = [t.strip() for t in sig.get("titles") or [] if t.strip()]
    site = re.sub(r"^(https?://)?(www\.)?", "", (sig.get("website") or "").strip()).rstrip("/").replace(NO_LINK_DOT, ".")
    if not (closers and titles and site):
        missing = [k for k, v in (("the closers", closers), ("the sender's title", titles), ("the client's website", site)) if not v]
        raise SetupError(f"The signature is missing {' and '.join(missing)}, and the approved client context doesn't say it. "
                         "Write it in the setup form (Change the settings and plan again).")
    return f"<div>{spin(closers)},</div><div>%sender-firstname%</div><div>{spin(titles)}</div><div>{site.replace('.', NO_LINK_DOT)}</div>"


# ---------- the signature, as the Campaign Setup SOP says (section 3) ----------
SOP_CLOSERS = ["Appreciate it", "Best", "Regards", "Cheers", "Thanks", "Take care"]
SIG_RULES = """Campaign Setup SOP, email signature:
- Use the sender's real job title at the client and spintax at least 2 variations.
- If the title is Sales or Marketing, use {Growth|Business Development|Development} instead.
- Titles look like: VP of ___, Head of ___, Director of ___, Chief ___ Officer, Founder, Co-Founder.
- Common spintax: {Founder|Co-Founder}; {CEO|Chief Executive Officer|Founder|Co-Founder}; {Vice President|VP} of {Growth|Business Development};
  Head of {Growth|Business Development}; Director of {Growth|Business Development}; {CRO|Chief Revenue Officer}."""


def senders(sl, tag=None):
    """The names the client's mailboxes send as (most used first)."""
    from collections import Counter
    c, offset = Counter(), 0
    while True:
        page = sl.get("/email-accounts/", {"offset": offset, "limit": 100}) or []
        for a in page:
            if not tag or any(str(t.get("tag_name") or "").strip().lower() == tag.strip().lower() for t in a.get("tags") or []):
                if a.get("from_name"):
                    c[a["from_name"].strip()] += 1
        if len(page) < 100:
            break
        offset += 100
    return [n for n, _ in c.most_common(3)]


def _ask_signature(client, names, ctx_md):
    import anthropic
    schema = {"type": "object", "additionalProperties": False, "required": ["website", "titles", "sender", "evidence"],
              "properties": {"website": {"type": "string", "description": "the client's own website domain, e.g. clear-tech.com"},
                             "titles": {"type": "array", "items": {"type": "string"}, "description": "2 to 4 variations of the sender's title"},
                             "sender": {"type": "string"}, "evidence": {"type": "string", "description": "the context line the title comes from"}}}
    prompt = (f"Client: {client}\nThe client's mailboxes send as: {', '.join(names) or '(unknown)'}\n\n{SIG_RULES}\n\n"
              "From the client context below, give the client's website and the sender's title variations for the email signature. "
              "The sender is the person the mailboxes send as (or the sender the context names). Use only what the context says; "
              "if the sender's title isn't in it, return no titles. Give each variation as plain text (no braces), e.g. "
              '["Co-Founder", "CTIO"] or ["Head of Growth", "Head of Business Development"].\n\nCLIENT CONTEXT:\n' + ctx_md[:30000])
    r = anthropic.Anthropic(timeout=90, max_retries=2).messages.create(
        model="claude-sonnet-5-5", max_tokens=1500, messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}})
    return json.loads("".join(b.text for b in r.content if b.type == "text"))


def signature_defaults(client, sl=None, tag=MAILBOX_TAG):
    """{closers, titles, website, sender, note}: the SOP closers, and the website and sender title read from the client's
    approved context (the sender is who the Main Batch mailboxes send as). Saved per client, so it runs once."""
    import targeting
    saved = (store.get_doc("setup/" + _slug(client)) or {}).get("data") or {}
    sig = dict(saved.get("signature") or {})
    out = {"closers": sig.get("closers") or SOP_CLOSERS, "titles": sig.get("titles") or [], "website": sig.get("website") or "",
           "sender": sig.get("sender") or "", "note": sig.get("note") or ""}
    if out["titles"] and out["website"]:
        return out
    ctx = targeting.context(client)
    if not ctx:
        out["note"] = "Approve the client context to fill the sender title and website automatically."
        return out
    names = []
    try:
        names = senders(sl or SL_FOR(client), tag)
    except Exception:  # noqa: BLE001 - the names only help; the context alone often names the sender
        pass
    m = re.search(r"website:\s*([a-z0-9.-]+\.[a-z]{2,})", ctx["context_md"], re.I)
    try:
        got = _ask_signature(client, names, ctx["context_md"])
    except Exception as e:  # noqa: BLE001
        got = {"website": "", "titles": [], "sender": "", "evidence": f"couldn't read the context ({type(e).__name__})"}
    out["website"] = out["website"] or re.sub(r"^(https?://)?(www\.)?", "", got.get("website") or (m.group(1) if m else "")).rstrip("/")
    out["titles"] = out["titles"] or [t.strip() for t in got.get("titles") or [] if t.strip()][:4]
    out["sender"] = got.get("sender") or (names[0] if names else "")
    out["note"] = (f"Sender {out['sender']}: {got.get('evidence')}" if out["titles"] else
                   f"The context doesn't give {out['sender'] or 'the sender'}'s title: write it here.")
    store.set_doc("setup/" + _slug(client), {**saved, "signature": {**sig, **{k: out[k] for k in ("closers", "titles", "website", "sender", "note")}}}, "setup")
    return out


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:80]


def variables(s):
    return set(re.findall(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", s or ""))


def sequence_steps(copy, sig, mode):
    sig_h = signature_html(sig)
    if mode == "all":
        variants = [{"label": chr(65 + i), "subject": f"{{{{Subject_{v['id']}}}}}", "bodyHtml": f"{{{{Email_{v['id']}}}}}<br>{sig_h}"}
                    for i, v in enumerate(copy["variants"])]
    else:
        variants = [{"label": "A", "subject": "{{Email_Subject}}", "bodyHtml": f"{{{{Email_Copy}}}}<br>{sig_h}"}]
    steps = [{"delayDays": 1, "variants": variants}]
    for f in copy["followups"]:
        body = followup_html(f["body"])
        steps.append({"delayDays": max(int(f.get("delay_days") or 3), MIN_FU_DELAY), "variants": [{"label": "A", "subject": "", "bodyHtml": body}]})
    return steps


FOLLOWUP_SIGNOFF = "- %sender-firstname%"
_SIGNOFF_END = re.compile(r"(?:\s*\n)+\s*(?:-\s*)?(?:\{\{\s*sender_first_name\s*\}\}|%sender-(?:first)?name%)\s*$", re.I)


def followup_html(text):
    """A follow up as the SOP shapes it: the message, its last line, then "- %sender-firstname%". Whatever sign-off the writer
    added at the end (the sender's name) is replaced by that one line; never the full signature."""
    t = (text or "").replace("\r\n", "\n").strip()
    while _SIGNOFF_END.search(t):
        t = _SIGNOFF_END.sub("", t).strip()
    t = t.replace("{{sender_first_name}}", "%sender-firstname%")
    return text_html(t) + f"<div>{FOLLOWUP_SIGNOFF}</div>"


def sequences_payload(steps):
    out = []
    for i, s in enumerate(steps):
        item = {"seq_number": i + 1, "seq_delay_details": {"delay_in_days": s["delayDays"]}}
        if len(s["variants"]) > 1:
            item["seq_variants"] = [{"subject": v["subject"], "email_body": v["bodyHtml"], "variant_label": v["label"]} for v in s["variants"]]
        else:
            item["subject"], item["email_body"] = s["variants"][0]["subject"], s["variants"][0]["bodyHtml"]
        out.append(item)
    return out


def steps_from_smartlead(seqs):
    out = []
    for s in sorted(seqs or [], key=lambda s: s.get("seq_number") or 0):
        d = s.get("seq_delay_details") or {}
        vs = [{"subject": v.get("subject") or "", "bodyHtml": v.get("email_body") or "", "label": v.get("variant_label") or chr(65 + i)}
              for i, v in enumerate([v for v in (s.get("sequence_variants") or s.get("seq_variants") or []) if not v.get("is_deleted")])]
        if not vs:
            vs = [{"subject": s.get("subject") or "", "bodyHtml": s.get("email_body") or "", "label": "A"}]
        out.append({"delayDays": int(d.get("delay_in_days") or d.get("delayInDays") or 1), "variants": vs})
    return out


# ---------- leads ----------

def lead_objects(rows, copy, mode, source):
    out, removed, seen = [], {}, set()
    vids = [v["id"] for v in copy["variants"]]
    for r in rows:
        e = (r.get("email") or "").strip().lower()
        bump = lambda k: removed.__setitem__(k, removed.get(k, 0) + 1)
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", e):
            bump("invalid email"); continue
        if e in seen:
            bump("duplicate"); continue
        ems = r.get("emails") or {}
        custom = {"Title": r.get("title"), "Source": source, "Segment": r.get("segment"), "Industry": r.get("industry")}
        if mode == "all":
            if any(not (ems.get(v) or {}).get("body") for v in vids):
                bump("an email is missing"); continue
            for v in vids:
                custom[f"Email_{v}"] = body_html(ems[v]["body"])
                custom[f"Subject_{v}"] = no_links(ems[v].get("subject") or next(x["subject"] for x in copy["variants"] if x["id"] == v))
        else:
            got = [v for v in vids if (ems.get(v) or {}).get("body")]
            if not got:
                bump("an email is missing"); continue
            v = got[0]
            custom.update({"Email_Copy": body_html(ems[v]["body"]), "Variant": v,
                           "Email_Subject": no_links(ems[v].get("subject") or next(x["subject"] for x in copy["variants"] if x["id"] == v))})
        lead = {"email": e, "first_name": r.get("first"), "last_name": r.get("last"), "company_name": r.get("company"),
                "website": r.get("domain") or r.get("website"), "linkedin_profile": r.get("linkedin"), "location": r.get("location")}
        lead = {k: v for k, v in lead.items() if v}
        lead["custom_fields"] = {k: v for k, v in custom.items() if v}
        seen.add(e)
        out.append(lead)
    return out, removed


def body_html(text):
    import emailrun
    return emailrun.body_html(text)


# ---------- checklist (qa.mjs) ----------

def _c(check, status, detail=""):
    return {"check": check, "status": status, "detail": detail}


def checklist(spec, name, sched, settings, steps, accounts, leads, sub, live=False):
    out = [_c("Name prefix matches reply-agent type", PASS if name.startswith(spec["type"] + "_") else FAIL, f"'{name}'")]
    out.append(_c("Schedule timezone is LA", PASS if sched.get("timezone", TIMEZONE) == TIMEZONE else FAIL, str(sched.get("timezone"))))
    out.append(_c("Schedule is Mon-Fri", PASS if sorted(map(int, sched.get("days_of_the_week") or DAYS)) == DAYS else FAIL))
    out.append(_c(f"{MIN_GAP} minutes between emails", PASS if int(sched.get("min_time_btw_emails") or MIN_GAP) == MIN_GAP else FAIL))
    pd = sched.get("max_new_leads_per_day")
    out.append(_c(f"New leads per day >= {MIN_PER_DAY}", WARN if pd is None else PASS if int(pd) >= MIN_PER_DAY else FAIL, str(pd)))
    tr = settings.get("track_settings") or []
    out.append(_c("Open and click tracking OFF", PASS if {"DONT_EMAIL_OPEN", "DONT_LINK_CLICK"} <= set(tr) else (FAIL if tr else WARN), str(tr)))
    out.append(_c("Plain text ON", PASS if settings.get("send_as_plain_text") in (True, None) else FAIL))
    out.append(_c("Stop lead on reply", PASS if settings.get("stop_lead_settings", "REPLY_TO_AN_EMAIL") == "REPLY_TO_AN_EMAIL" else FAIL))
    if not steps:
        out.append(_c("Sequence has steps", FAIL, "no steps"))
    else:
        delays = [s["delayDays"] for s in steps[1:]]
        out.append(_c(f"Follow-up delay >= {MIN_FU_DELAY} days", FAIL if any(d < MIN_FU_DELAY for d in delays) else PASS, str(delays)))
        if len(steps) < 2:
            out.append(_c("Has a follow-up email", WARN, "only one step"))
        nosub = [v["label"] for v in steps[0]["variants"] if not v["subject"].strip()]
        out.append(_c("Step 1 has a subject in every variant", FAIL if nosub else PASS, ", ".join(nosub)))
        fu = [str(i + 2) for i, s in enumerate(steps[1:]) if any(v["subject"].strip() for v in s["variants"])]
        out.append(_c("Follow-ups have empty subject (same thread)", WARN if fu else PASS, ", ".join(fu)))
        nosig = [f"{i + 1}{v['label']}" for i, s in enumerate(steps) for v in s["variants"] if "%sender" not in v["bodyHtml"]]
        out.append(_c("Signature present in every email", FAIL if nosig else PASS, ", ".join(nosig)))
        full = re.compile(r"%sender-(?:first)?name%</div>\s*<div>[^<]+</div>\s*<div>[^<]*" + NO_LINK_DOT)  # name, title, website
        fullfu = [str(i + 2) for i, s in enumerate(steps[1:]) for v in s["variants"] if full.search(v["bodyHtml"])]
        out.append(_c("Follow-ups end with '- sender name', not the full signature (SOP)", FAIL if fullfu else PASS, ", ".join(fullfu)))
        bad = [f"{i + 1}{v['label']}" for i, s in enumerate(steps) for v in s["variants"] if LINK_RE.search(v["bodyHtml"]) or "&nbsp;" in v["bodyHtml"] or "style=" in v["bodyHtml"]]
        out.append(_c("HTML clean (no links, styles, &nbsp;)", FAIL if bad else PASS, ", ".join(bad)))
    out.append(_c("Mailboxes attached", PASS if accounts else FAIL, f"{len(accounts)} mailboxes"))
    off = [str(a.get("from_email") or a.get("id")) for a in accounts if a.get("is_smtp_success") is False or a.get("is_imap_success") is False]
    out.append(_c("Mailboxes connected (SMTP/IMAP OK)", FAIL if off else PASS, ", ".join(off[:20])))
    used = set()
    for s in steps:
        for v in s["variants"]:
            used |= variables(v["bodyHtml"]) | variables(v["subject"])
    if not leads:
        out.append(_c("Leads ready", FAIL if not live else WARN, "no leads"))
    else:
        miss = sorted({u for u in used for l in leads if not ({**l, **l.get("custom_fields", {})}).get(u)})
        out.append(_c("Every lead has every variable the copy uses", FAIL if miss else PASS, ", ".join(miss) or ", ".join(sorted(used))))
        links = sum(1 for l in leads for k, v in (l.get("custom_fields") or {}).items() if k.startswith("Email_") and LINK_RE.search(str(v)))
        out.append(_c("No links in the per-lead emails", WARN if links else PASS, f"{links} emails have a link" if links else ""))
    if spec.get("subsequence", {}).get("mode") == "none":
        out.append(_c("Goal subsequence created", WARN, "skipped: link one by hand or the reply agent has nowhere to push leads"))
    elif sub:
        out.append(_c("Goal subsequence " + ("created" if live else "planned"), PASS if sub.get("ok") else FAIL, sub.get("detail", "")))
        out.append(_c("Subsequence trigger conditions match the source subsequence", MANUAL, "the API can't read conditions, compare in the UI"))
    for m in ("Client blocklist uploaded to Smartlead global block list",
              "OOO: turn ON 'restart ai-categorised OOO when lead returns' on the campaign and the subsequence (the API rejects it)",
              "Reply-agent webhook connected", "Test email sent to yourself and reviewed: spacing, no links, variables and the sender name filled",
              "Peer review ticket: [CSM] Campaign Setup Review (Round Robin)"):
        out.append(_c(m, MANUAL))
    return out


# ---------- plan and build ----------

def next_business_day():
    d = date.today() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def tagged_accounts(sl, tag):
    """(ids, note): the client's Smartlead mailboxes with this tag that can send (SMTP and IMAP connected)."""
    want, ids, broken, offset = tag.strip().lower(), [], [], 0
    while True:
        page = sl.get("/email-accounts/", {"offset": offset, "limit": 100}) or []
        for a in page:
            if any(str(t.get("tag_name") or "").strip().lower() == want for t in a.get("tags") or []):
                if a.get("is_smtp_success") is False or a.get("is_imap_success") is False:
                    broken.append(a.get("from_email") or str(a.get("id")))
                else:
                    ids.append(int(a["id"]))
        if len(page) < 100:
            break
        offset += 100
    if not ids:
        raise SetupError(f"No connected mailbox in this client's Smartlead has the tag '{tag}'." +
                         (f" {len(broken)} have it but are disconnected." if broken else " Tag them in Smartlead, or copy the mailboxes of a live campaign."))
    note = f"{len(ids)} mailboxes tagged '{tag}'" + (f"; left out {len(broken)} that are disconnected ({', '.join(broken[:5])}{'…' if len(broken) > 5 else ''})" if broken else "")
    return ids, note


def validate(spec):
    p = []
    if spec.get("type") not in TYPES:
        p.append(f"type must be one of {', '.join(TYPES)}")
    if not str(spec.get("name") or "").startswith(f"{spec.get('type')}_"):
        p.append(f"the name must start with '{spec.get('type')}_' so the reply agent picks it up")
    s = spec.get("schedule") or {}
    if int(s.get("max_new_leads_per_day") or MIN_PER_DAY) < MIN_PER_DAY:
        p.append(f"new leads per day must be at least {MIN_PER_DAY} (SOP)")
    m = re.match(r"^(\d{2}):(\d{2})$", s.get("end_hour") or DEFAULT_END)
    if not m or not (END_RANGE[0] <= int(m[1]) <= END_RANGE[1]) or (int(m[1]) == END_RANGE[1] and int(m[2])):
        p.append("the end hour must be between 15:00 and 18:00")
    mb = spec.get("mailboxes") or {}
    if not (mb.get("source_campaign_id") or mb.get("ids") or str(mb.get("tag") or "").strip()):
        p.append("say which mailboxes: a Smartlead tag (Main Batch), a live campaign to copy them from, or their ids")
    if not spec.get("source"):
        p.append("the Source tag is missing (e.g. aiark_us_net_new)")
    if p:
        raise SetupError("Fix these first: " + "; ".join(p))


def schedule_payload(spec):
    s = spec.get("schedule") or {}
    out = {"timezone": TIMEZONE, "days_of_the_week": DAYS, "start_hour": f"{START_HOUR:02d}:{random.randint(*START_MINUTES):02d}",
           "end_hour": s.get("end_hour") or DEFAULT_END, "min_time_btw_emails": MIN_GAP,
           "max_new_leads_per_day": int(s.get("max_new_leads_per_day") or MIN_PER_DAY)}
    out["schedule_start_time"] = f"{s.get('start_date') or next_business_day()}T00:00:00.000Z"
    return out


TEMPLATE_NAME = "default campaign template"   # every client's "TYPE_ DEFAULT CAMPAIGN TEMPLATE" campaign in Smartlead


def find_subsequence(sl, ctype):
    """The goal subsequence to copy. First the client's template campaign ("TYPE_ DEFAULT CAMPAIGN TEMPLATE"): its
    <type>_Subsequence if it has one, else its TYPE_SUBSEQUENCE (the follow up fields the reply agent fills, then the
    nudges). Else the newest <type>_ subsequence of any campaign, as the campaign builder does."""
    camps = sl.get("/campaigns/") or []
    tpl = [c for c in camps if TEMPLATE_NAME in str(c.get("name", "")).lower() and not c.get("parent_campaign_id")]
    tpl_ids = {c.get("id") for c in tpl}
    kids = [c for c in camps if c.get("parent_campaign_id") in tpl_ids]
    for want in (ctype.lower() + "_subsequence", "type_subsequence"):
        hit = sorted((c for c in kids if str(c.get("name", "")).strip().lower() == want), key=lambda c: c.get("id") or 0, reverse=True)
        if hit:
            return hit[0]
    kids = [c for c in camps if c.get("parent_campaign_id") and str(c.get("name", "")).startswith(ctype + "_")]
    kids.sort(key=lambda c: c.get("id") or 0, reverse=True)
    return kids[0] if kids else None


def step(job, budget=200):
    st, t0 = job["state"], time.time()
    if job["stage"] == "plan":
        _plan(job)
    elif job["stage"] == "build":
        _build(job, t0, budget)
    elif job["stage"] == "qa":
        _live_qa(job)
    return job


def _leads(job):
    st = job["state"]
    rows = store.get_rows(st["email_job_id"], ["done"])
    return lead_objects(rows, st["copy"], st["mode"], st["spec"]["source"])


def _plan(job):
    st, spec = job["state"], job["state"]["spec"]
    mb = spec.setdefault("mailboxes", {})
    if not (mb.get("source_campaign_id") or mb.get("ids") or mb.get("tag")):
        mb["tag"] = MAILBOX_TAG
    validate(spec)
    sl = SL_FOR(job["client"])
    sig = spec.setdefault("signature", {})
    if not (sig.get("closers") and sig.get("titles") and sig.get("website")):  # fill what's missing as the SOP says
        d = signature_defaults(job["client"], sl, mb.get("tag") or MAILBOX_TAG)
        for k in ("closers", "titles", "website"):
            sig[k] = sig.get(k) or d[k]
    names = [c.get("name") for c in (sl.get("/campaigns/") or [])]
    if spec["name"] in names and not st.get("campaign_id"):
        raise SetupError(f"A campaign named '{spec['name']}' already exists in Smartlead. Change the name.")
    mb = spec["mailboxes"]
    if mb.get("source_campaign_id") or mb.get("ids"):
        accounts = (sl.get(f"/campaigns/{mb['source_campaign_id']}/email-accounts") or []) if mb.get("source_campaign_id") \
            else [sl.get(f"/email-accounts/{i}") for i in mb["ids"]]
        st["account_ids"] = [int(a["id"]) for a in accounts if isinstance(a, dict) and a.get("id") is not None]
        st["mailbox_note"] = f"{len(st['account_ids'])} mailboxes " + (f"copied from campaign {mb['source_campaign_id']}" if mb.get("source_campaign_id") else "by id")
    else:
        st["account_ids"], st["mailbox_note"] = tagged_accounts(sl, mb["tag"])
        # tagged_accounts keeps only connected mailboxes; the checklist needs them as accounts (ids only, no secrets)
        accounts = [{"id": i, "is_smtp_success": True, "is_imap_success": True} for i in st["account_ids"]]
    sub = None
    spec.setdefault("subsequence", {"mode": "clone"})
    if spec["subsequence"].get("mode") != "none" and not spec["subsequence"].get("source_campaign_id"):
        found = find_subsequence(sl, spec["type"])  # the client's newest <type>_Subsequence, as the builder does
        if not found:
            raise SetupError(f"No subsequence to copy in {job['client']}'s Smartlead: no 'TYPE_ DEFAULT CAMPAIGN TEMPLATE' campaign with a "
                             f"TYPE_SUBSEQUENCE, and no {spec['type']}_Subsequence. Give a subsequence id, or choose no subsequence.")
        spec["subsequence"]["source_campaign_id"] = found["id"]
        spec["subsequence"]["source_name"] = found.get("name")
    if spec["subsequence"].get("mode") != "none":
        sub_steps = steps_from_smartlead(sl.get(f"/campaigns/{spec['subsequence']['source_campaign_id']}/sequences") or [])
        for s_ in sub_steps:  # the copied subsequence follows the same rule: no domain with a real dot
            for v_ in s_["variants"]:
                v_["bodyHtml"], v_["subject"] = _html_no_links(v_["bodyHtml"]), no_links(v_["subject"])
        st["sub_steps"] = sub_steps
        src = spec["subsequence"].get("source_name") or spec["subsequence"]["source_campaign_id"]
        sub = {"ok": bool(sub_steps), "detail": f"'{spec['type']}_Subsequence' copied from {src} ({spec['subsequence']['source_campaign_id']}, {len(sub_steps)} steps)"}
    steps = sequence_steps(st["copy"], spec["signature"], st["mode"])
    leads, removed = _leads(job)
    st["schedule"], st["steps"] = schedule_payload(spec), steps
    st["leads_ready"], st["leads_removed"] = len(leads), removed
    st["checks"] = checklist(spec, spec["name"], st["schedule"], campaign_settings(), steps, accounts, leads, sub)
    st["preview"] = [{"step": i + 1, "variant": v["label"], "subject": v["subject"], "body": html_text(v["bodyHtml"])} for i, s in enumerate(steps) for v in s["variants"]]
    if leads:
        lf = leads[0]["custom_fields"]
        st["preview_lead"] = {"email": leads[0]["email"], "fields": {k: html_text(v) if k.startswith("Email_") else v for k, v in lf.items()}}
    job["stage"] = "waiting"
    if any(c["status"] == FAIL for c in st["checks"]):
        job["status"] = "blocked"


def _mark(st, step, job=None):
    st.setdefault("done", [])
    if step not in st["done"]:
        st["done"].append(step)
    if job is not None:
        store.checkpoint(job)  # cut off after this, the next step does not create or send it again


def _build(job, t0, budget):
    st, spec = job["state"], job["state"]["spec"]
    sl = SL_FOR(job["client"])
    if not st.get("campaign_id"):
        resp = sl.post("/campaigns/create", {"name": spec["name"]})
        cid = resp.get("id") if isinstance(resp, dict) else None
        if not cid:
            raise SetupError(f"create campaign returned no id: {str(resp)[:200]}")
        st["campaign_id"] = cid
        _mark(st, "create", job)
    cid = st["campaign_id"]
    seq = sequences_payload(st["steps"])
    for name, call in (("schedule", lambda: sl.post(f"/campaigns/{cid}/schedule", st["schedule"])),
                       ("settings", lambda: sl.post(f"/campaigns/{cid}/settings", campaign_settings())),
                       ("sequences", lambda: sl.post(f"/campaigns/{cid}/sequences", {"sequences": seq})),
                       ("mailboxes", lambda: sl.post(f"/campaigns/{cid}/email-accounts", {"email_account_ids": st["account_ids"]}))):
        if name not in st.get("done", []):
            call(); _mark(st, name, job)
    if spec["subsequence"].get("mode") != "none":
        if not st.get("subsequence_id"):
            resp = sl.post("/campaigns/create-subsequence", {"parent_campaign_id": int(cid), "name": f"{spec['type']}_Subsequence", "conditionEvents": []})
            sid = (resp.get("id") or (resp.get("data") or {}).get("id")) if isinstance(resp, dict) else None
            if not sid:
                raise SetupError(f"create subsequence returned no id: {str(resp)[:200]}")
            st["subsequence_id"] = sid
            _mark(st, "subsequence_create", job)
        sid = st["subsequence_id"]
        sub_sched = {k: v for k, v in st["schedule"].items() if k != "schedule_start_time"}

        def sub_settings():
            try:
                return sl.post(f"/campaigns/{sid}/settings", {**campaign_settings(), "ignore_ss_mailbox_sending_limit": True})
            except SetupError as e:
                if "HTTP 400" not in str(e):
                    raise
                st.setdefault("notes", []).append("The subsequence's 'ignore mailbox sending limit' was refused by the API: set it in the UI.")
                return sl.post(f"/campaigns/{sid}/settings", campaign_settings())
        for name, call in (("subsequence_schedule", lambda: sl.post(f"/campaigns/{sid}/schedule", sub_sched)),
                           ("subsequence_settings", sub_settings),
                           ("subsequence_sequences", lambda: sl.post(f"/campaigns/{sid}/sequences", {"sequences": sequences_payload(st["sub_steps"])})),
                           ("subsequence_mailboxes", lambda: sl.post(f"/campaigns/{sid}/email-accounts", {"email_account_ids": st["account_ids"]}))):
            if name not in st.get("done", []):
                call(); _mark(st, name, job)
    if "leads" not in st.get("done", []):
        leads, _ = _leads(job)
        settings = {"ignore_global_block_list": False, "ignore_unsubscribe_list": False, "ignore_community_bounce_list": True,
                    "ignore_duplicate_leads_in_other_campaign": not spec.get("reuse_leads")}
        totals, sent = st.setdefault("upload_totals", {}), st.setdefault("batches", [])
        for i in range(0, len(leads), BATCH):
            b = i // BATCH
            if b in sent:
                continue
            if time.time() - t0 > budget:
                return
            resp = sl.post(f"/campaigns/{cid}/leads", {"lead_list": leads[i:i + BATCH], "settings": settings})
            resp = resp if isinstance(resp, dict) else {"raw": resp}
            for k, v in resp.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    totals[k] = totals.get(k, 0) + v
            sent.append(b)
            store.checkpoint(job)
            if resp.get("is_lead_limit_exhausted"):
                raise SetupError("Smartlead says the account's lead limit is exhausted. Clean up finished campaigns (SOP §8), then press Continue: "
                                 "it uploads only the batches still missing.")
        _mark(st, "leads", job)
    job["stage"] = "qa"


def update_followups(job):
    """A draft built before a follow-up rule changed: rewrite its follow-up steps in place with today's rules (the same
    campaign, same step ids; step 1 and its variants are sent back exactly as they are). Never starts the campaign."""
    st, spec = job["state"], job["state"]["spec"]
    if not st.get("campaign_id"):
        raise SetupError("This setup has no campaign in Smartlead yet.")
    sl = SL_FOR(job["client"])
    cid = st["campaign_id"]
    camp = sl.get(f"/campaigns/{cid}") or {}
    if str(camp.get("status") or "DRAFTED").upper() not in ("DRAFTED", "DRAFT"):
        raise SetupError(f"Campaign {cid} is {camp.get('status')}, not a draft: change its follow-ups by hand in Smartlead.")
    live = sorted(sl.get(f"/campaigns/{cid}/sequences") or [], key=lambda s: s.get("seq_number") or 0)
    new = sequence_steps(st["copy"], spec["signature"], st["mode"])
    payload, changed = [], []
    for s in live:
        n = int(s.get("seq_number") or 0)
        d = s.get("seq_delay_details") or {}
        item = {"id": s["id"], "seq_number": n, "seq_delay_details": {"delay_in_days": d.get("delay_in_days") or d.get("delayInDays") or 1}}
        vs = [v for v in (s.get("sequence_variants") or s.get("seq_variants") or []) if not v.get("is_deleted")]
        if n >= 2 and n - 1 < len(new):  # a follow up: today's body
            item["subject"], item["email_body"] = "", new[n - 1]["variants"][0]["bodyHtml"]
            changed.append(n)
        elif vs:
            item["seq_variants"] = [{"id": v["id"], "subject": v.get("subject") or "", "email_body": v.get("email_body") or "",
                                     "variant_label": v.get("variant_label")} for v in vs]
        else:
            item["subject"], item["email_body"] = s.get("subject") or "", s.get("email_body") or ""
        payload.append(item)
    if not changed:
        raise SetupError("This campaign has no follow-up steps to update.")
    sl.post(f"/campaigns/{cid}/sequences", {"sequences": payload})
    st.setdefault("notes", []).append(f"Follow-up steps {', '.join(map(str, changed))} updated in Smartlead with today's rules.")
    _live_qa(job)  # the checklist again, against the live campaign
    return changed


def _live_qa(job):
    st, spec = job["state"], job["state"]["spec"]
    sl = SL_FOR(job["client"])
    cid = st["campaign_id"]
    camp = sl.get(f"/campaigns/{cid}") or {}
    steps = steps_from_smartlead(sl.get(f"/campaigns/{cid}/sequences") or [])
    accounts = sl.get(f"/campaigns/{cid}/email-accounts") or []
    sub = None
    if st.get("subsequence_id"):
        sc = sl.get(f"/campaigns/{st['subsequence_id']}") or {}
        n = len(steps_from_smartlead(sl.get(f"/campaigns/{st['subsequence_id']}/sequences") or []))
        ok = str(sc.get("parent_campaign_id")) == str(cid) and n == len(st.get("sub_steps") or [])
        sub = {"ok": ok, "detail": f"id {st['subsequence_id']}, parent {sc.get('parent_campaign_id')}, {n} steps"}
    leads, _ = _leads(job)
    sched = camp.get("scheduler_cron_value") or {}
    sched = {"timezone": sched.get("tz") or TIMEZONE, "days_of_the_week": sched.get("days") or DAYS,
             "min_time_btw_emails": camp.get("min_time_btwn_emails") or MIN_GAP, "max_new_leads_per_day": camp.get("max_leads_per_day")}
    st["checks"] = checklist(spec, camp.get("name") or spec["name"], sched, camp, steps, accounts, leads, sub, live=True)
    st["status_in_smartlead"] = camp.get("status") or "DRAFTED"
    job["stage"], job["status"] = "done", "done"
