"""Company signals: check a list of companies for what THIS campaign is looking for, before looking for people there.

A CSM writes 1 to 3 yes/no questions for the campaign ("does the site show they adopted an AI tool?"). For each company:
  1. read its website: the homepage and up to 3 pages that look relevant (AI, news, press, careers...). Free, and kept
     30 days so the next campaign on the same companies doesn't read them again.
  2. Claude Haiku answers each question from those pages only: yes / no / unclear, the signal in a few words, the exact
     quote and the page it's on. A quote that isn't really on the page turns the answer into "unclear".
  3. when the site can't be read (about 40% block a plain fetch) or the answer is unclear, a web search on the company
     (Claude's web search, about 2 cents) answers instead. News and press releases count when they name the tool.
  4. a site that can't be read and has no search answer is "couldn't check", never a silent "no".

Runs as a background job (lib/jobs.py, kind "signals"):
  collect   companies from AI Ark company search, AI Ark job posts, DiscoLike or a pasted list (lib/sources.py). Job posts
            are a signal of their own: each company carries its newest post as "hiring", and the questions are optional
  trial     the first 20 companies, so the CSM can read the answers and fix the questions (a few cents)
  waiting   the CSM approves the trial (the cost of the rest is shown from what the trial really cost), or changes the
            questions and runs the trial again
  check     the rest of the companies
  done      the companies that pass go to Lead Search: people search limited to those companies (lib/leads.py), and
            each lead carries the signal, the quote and the link into the list and the copy.

Costs (tested 2026-11-24 on 28 financial-services companies): about $0.001 per company when the site can be read,
about $0.022 when it needs web search ($10 per 1,000 searches plus Haiku tokens).
"""
import json, os, re, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor

import store
import sources
from sources import JobError, clean_domain, parse_list  # noqa: F401 - one error type for the whole check

MODEL = os.environ.get("SIGNALS_MODEL") or "claude-haiku-5-5"
PRICE = {"in": 0.10, "out": 0.50}           # USD per million tokens, Haiku 5.5
SEARCH_USD = 0.01                           # per web search
TRIAL = 20
MAX_COMPANIES = sources.MAX_COMPANIES
FIXED = {"jobs": [{"key": "hiring", "label": "Hiring", "question": "Has an open job post that matches (AI Ark job posts)."}]}
MAX_QUESTIONS = 3
SITE_TTL = 30 * 86400
SITE_CHARS, SUB_CHARS, SUB_PAGES = 9000, 4000, 3
PARALLEL = 8
EST = {"site": 0.0012, "search": 0.023, "blocked_share": 0.4}
PICK = re.compile(r"(^|/|-)(ai|artificial-intelligence|machine-learning|news|newsroom|press|media|innovation|technology|"
                  r"insights|blog|stories|careers|jobs|about|solutions|products|platform)(/|-|$)", re.I)

# ---------- outside calls (replaceable in tests) ----------

def _reader():
    import reader
    return reader


def _client():
    import anthropic
    return anthropic.Anthropic(timeout=90, max_retries=2)


# ---------- questions and companies ----------

def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s or "").lower()).strip("_")[:24]


def clean_questions(qs, optional=False):
    out, seen = [], set()
    for q in qs or []:
        text = str(q.get("question") or "").strip()
        label = str(q.get("label") or "").strip() or text[:30]
        if not text:
            continue
        key = slug(q.get("key") or label) or f"q{len(out) + 1}"
        while key in seen:
            key += "_2"
        seen.add(key)
        out.append({"key": key, "label": label, "question": text})
    if not out and not optional:
        raise JobError("Write at least one question for this campaign.")
    if len(out) > MAX_QUESTIONS:
        raise JobError(f"At most {MAX_QUESTIONS} questions per check.")
    return out


# ---------- reading the website (free, kept 30 days) ----------

def site_pages(domain, fresh=False):
    """{"pages": [{url, text}]} or {"error": why}."""
    key = "sites/" + domain
    if not fresh:
        hit = store.get_doc(key)
        if hit and time.time() - (hit.get("updated_at") or 0) < SITE_TTL:
            return hit["data"]
    rd = _reader()
    try:
        final, _, raw = rd._get("https://" + domain)
    except rd.ReadError as e:
        try:
            final, _, raw = rd._get("https://www." + domain)
        except rd.ReadError:
            out = {"error": str(e)}
            store.set_doc(key, out, "signals")
            return out
    title, desc, text, links = rd._html_text(raw)
    pages = [{"url": final, "text": ((title + "\n") if title else "") + ((desc + "\n") if desc else "") + text[:SITE_CHARS]}]
    host, seen = urllib.parse.urlparse(final).hostname, {final}
    for href in links:
        u = urllib.parse.urljoin(final, href).split("#")[0].split("?")[0]
        p = urllib.parse.urlparse(u)
        if p.hostname == host and u not in seen and PICK.search(p.path):
            seen.add(u)
            try:
                _, _, r2 = rd._get(u, timeout=8)
                pages.append({"url": u, "text": rd._html_text(r2)[2][:SUB_CHARS]})
            except rd.ReadError:
                pass
            if len(pages) > SUB_PAGES:
                break
    out = {"pages": pages} if sum(len(p["text"]) for p in pages) > 300 else {"error": "the site shows almost no text without JavaScript"}
    store.set_doc(key, out, "signals")
    return out


# ---------- asking Claude ----------

RULES = ("Count only something concrete and specific to this company. Generic marketing words ('innovative', 'data-driven', "
         "'cutting-edge') and articles about the topic in general do not count. 'unclear' means there is a hint but not "
         "enough to say yes. The evidence quote must be exact words copied from what you read, at most 200 characters.")


def _qblock(questions):
    return "\n".join(f'- key "{q["key"]}" ({q["label"]}): {q["question"]}' for q in questions)


def _schema(keys):
    one = {"type": "object", "additionalProperties": False, "required": ["key", "verdict", "signal", "evidence_quote", "source_url"],
           "properties": {"key": {"type": "string", "enum": keys}, "verdict": {"type": "string", "enum": ["yes", "no", "unclear"]},
                          "signal": {"type": "string", "description": "what was found, in a few words; empty if nothing"},
                          "evidence_quote": {"type": "string", "description": "exact words from the page; empty if nothing"},
                          "source_url": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["answers"],
            "properties": {"answers": {"type": "array", "items": one}}}


def _usage_cost(u):
    tin = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
    return tin * PRICE["in"] / 1e6 + (u.output_tokens or 0) * PRICE["out"] / 1e6


def _parse(text):
    try:
        js = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return {}
    return {a.get("key"): a for a in js.get("answers") or [] if isinstance(a, dict)}


def ask_site(company, questions, pages):
    """-> (answers by key, usd). Answers only from the company's own pages."""
    body = "\n\n".join(f"=== PAGE {p['url']} ===\n{p['text']}" for p in pages)
    prompt = (f"Company: {company.get('name') or company['domain']} (website {company['domain']})\n\n"
              f"Answer each question about this company using ONLY the website pages below, not what you already know.\n"
              f"{_qblock(questions)}\n\n{RULES}\n\n{body}")
    r = _client().messages.create(model=MODEL, max_tokens=3000, messages=[{"role": "user", "content": prompt}],
                                  output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _schema([q["key"] for q in questions])}})
    if r.stop_reason == "refusal":
        return {}, _usage_cost(r.usage)
    return _parse("".join(b.text for b in r.content if b.type == "text")), _usage_cost(r.usage)


def ask_search(company, questions):
    """-> (answers by key, usd, searches). Claude's web search: the company's own site and press first, then news."""
    n = company.get("name") or company["domain"]
    prompt = (f"Company: {n} (website {company['domain']})\n\nUse web_search to answer each question about this company. "
              f"Prefer the company's own site and press releases; news, vendor case studies and job posts about this company also "
              f"count when they name the specific thing. Make sure results are about this company, not one with a similar name. "
              f"Base the answers only on what the searches return.\n{_qblock(questions)}\n\n{RULES}\n\n"
              'Finish with only a JSON object: {"answers": [{"key": "...", "verdict": "yes"|"no"|"unclear", "signal": "...", '
              '"evidence_quote": "...", "source_url": "..."}]} with one answer per key.')
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": max(2, len(questions))}]
    msgs, usd, searches = [{"role": "user", "content": prompt}], 0.0, 0
    c = _client()
    for _ in range(3):  # a long server-side search loop pauses; send it back to continue
        r = c.messages.create(model=MODEL, max_tokens=4000, tools=tools, messages=msgs)
        usd += _usage_cost(r.usage)
        stu = getattr(r.usage, "server_tool_use", None)
        searches += getattr(stu, "web_search_requests", 0) or 0
        if r.stop_reason != "pause_turn":
            break
        msgs = [msgs[0], {"role": "assistant", "content": r.content}]
    usd += searches * SEARCH_USD
    return _parse("".join(b.text for b in r.content if b.type == "text")), usd, searches


def _norm(s):
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


def _answer(a, via, note=""):
    v = a.get("verdict") if a.get("verdict") in ("yes", "no", "unclear") else "unclear"
    return {"verdict": v, "signal": (a.get("signal") or "")[:200], "quote": (a.get("evidence_quote") or "")[:300],
            "url": (a.get("source_url") or "")[:500], "via": via, **({"note": note} if note else {})}


def check(company, questions, search="fallback"):
    """One company -> {answers: {key: {verdict, signal, quote, url, via}}, site, usd, searches}.
    search: "fallback" (blocked site or unclear answer), "always_on_no" (also when the site says no), "off"."""
    keys = [q["key"] for q in questions]
    site = site_pages(company["domain"])
    answers, usd, searches = {}, 0.0, 0
    if site.get("pages"):
        got, usd = ask_site(company, questions, site["pages"])
        text = _norm(" ".join(p["text"] for p in site["pages"]))
        for k in keys:
            a = got.get(k) or {"verdict": "unclear"}
            q = _norm(a.get("evidence_quote"))
            if a.get("verdict") == "yes" and (not q or q[:60] not in text):
                answers[k] = _answer({**a, "verdict": "unclear"}, "site", "the quote isn't on the page")
            else:
                answers[k] = _answer(a, "site")
    need = []
    if search != "off":
        for q in questions:
            v = answers.get(q["key"], {}).get("verdict")
            if v in (None, "unclear") or (search == "always_on_no" and v == "no"):
                need.append(q)
    if need:
        got, u2, searches = ask_search(company, need)
        usd += u2
        for q in need:
            a, before = got.get(q["key"]), answers.get(q["key"], {}).get("verdict")
            # the search answer wins when it found something, or when the site gave no answer of its own
            if a and (a.get("verdict") == "yes" or before is None or (before == "unclear" and a.get("verdict") == "no")):
                answers[q["key"]] = _answer(a, "search")
    for k in keys:
        answers.setdefault(k, {"verdict": "unchecked", "signal": "", "quote": "", "url": "", "via": "",
                               "note": "couldn't read the site" + ("" if search == "off" else " or find it in a search")})
    return {"answers": answers, "site": "read" if site.get("pages") else site.get("error"), "usd": round(usd, 5), "searches": searches}


def passes(answers, keys, rule="all"):
    if not keys:  # job posts with no questions: the open post is the signal
        return True
    vs = [(answers or {}).get(k, {}).get("verdict") for k in keys]
    return all(v == "yes" for v in vs) if rule == "all" else any(v == "yes" for v in vs)


# ---------- the job ----------

def estimate(n, search="fallback"):
    lo = n * EST["site"]
    if search == "off":
        return {"usd": round(lo, 2), "usd_max": round(lo, 2)}
    share = 1.0 if search == "always_on_no" else EST["blocked_share"]
    return {"usd": round(lo + n * share * EST["search"], 2), "usd_max": round(n * (EST["site"] + EST["search"]), 2)}


def new_state(source, questions, rule, search, campaign):
    return {"source": source, "questions": questions, "fixed": FIXED.get(source.get("type"), []), "collect": {}, "rule": rule if rule in ("all", "any") else "all",
            "search": search if search in ("fallback", "always_on_no", "off") else "fallback", "campaign": campaign,
            "spend": {}, "notes": [], "page": 0, "companies": 0}


def all_keys(st):
    return [q["key"] for q in st["questions"]] + [q["key"] for q in st.get("fixed") or []]


def step(job, budget=200):
    st, t0 = job["state"], time.time()
    if job["stage"] == "collect":
        if sources.collect(job, t0, budget):
            if not st["companies"]:
                raise JobError("No companies with a website came back from this source.")
            if st["questions"]:
                job["stage"] = "trial"
            else:  # nothing to check: every company passes on its job post
                job["stage"], job["status"] = "done", "done"
    elif job["stage"] in ("trial", "check"):
        _check(job, t0, budget)
    return job


def _check(job, t0, budget):
    st = job["state"]
    trial = job["stage"] == "trial"
    while time.time() - t0 < budget - 45:
        rows = store.get_rows(job["id"], ["todo"], limit=PARALLEL)
        if trial:
            rows = [r for r in rows if r["idx"] < TRIAL]
        if not rows:
            break
        with ThreadPoolExecutor(PARALLEL) as ex:
            res = list(ex.map(lambda r: _safe_check(r, st), rows))
        for r, out in zip(rows, res):
            if out.get("error"):
                r["stage"], r["error"] = "failed", out["error"]
            else:
                out["answers"] = {**(r.get("answers") or {}), **out["answers"]}  # keeps the job post's "hiring"
                r.update(out)
                r["stage"] = "done"
                st["spend"]["claude_usd"] = round(st["spend"].get("claude_usd", 0) + out["usd"], 4)
                if out["searches"]:
                    st["spend"]["web_searches"] = st["spend"].get("web_searches", 0) + out["searches"]
        store.set_rows(job["id"], rows)
        store.checkpoint(job)
    left = store.get_rows(job["id"], ["todo"], limit=1)
    if trial and (not left or left[0]["idx"] >= TRIAL):
        done = store.get_rows(job["id"], ["done"], limit=TRIAL)
        st["trial_usd"] = round(sum(r.get("usd", 0) for r in done), 4)
        st["trial_n"] = len(done)
        job["stage"] = "waiting"
    elif not trial and not left:
        job["stage"], job["status"] = "done", "done"


def _safe_check(r, st):
    try:
        return check(r, st["questions"], st["search"])
    except Exception as e:  # noqa: BLE001 - one company failing never stops the list; "retry failed" runs it again
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def full_estimate(job):
    """Cost of the companies not checked yet, from what the trial really cost per company."""
    st = job["state"]
    left = store.row_counts(job["id"]).get("todo", 0)
    per = (st.get("trial_usd") or 0) / st["trial_n"] if st.get("trial_n") else None
    est = estimate(left, st["search"])
    if per is not None:
        est["usd"] = round(per * left, 2)
    return {"companies": left, "per_company": round(per, 4) if per is not None else None, **est}


def retry_trial(job, questions=None, search=None, rule=None):
    """New questions (or settings): the trial companies are checked again; the website pages are kept, so it only costs Claude."""
    st = job["state"]
    if questions:
        st["questions"] = clean_questions(questions)
    if search in ("fallback", "always_on_no", "off"):
        st["search"] = search
    if rule in ("all", "any"):
        st["rule"] = rule
    rows = store.get_rows(job["id"], ["done", "failed"])
    rows = [r for r in rows if r["idx"] < TRIAL]
    fixed = {q["key"] for q in st.get("fixed") or []}
    for r in rows:
        r["answers"] = {k: v for k, v in (r.get("answers") or {}).items() if k in fixed}
        for k in ("site", "usd", "searches", "error"):
            r.pop(k, None)
        r["stage"] = "todo"
    store.set_rows(job["id"], rows)
    st.pop("trial_usd", None); st.pop("trial_n", None)
    job["stage"], job["status"] = "trial", "running"


def retry_failed(job):
    rows = store.get_rows(job["id"], ["failed"])
    for r in rows:
        r.pop("error", None)
        r["stage"] = "todo"
    store.set_rows(job["id"], rows)
    if rows and job["stage"] == "done":
        job["stage"] = "check"
    return len(rows)


def results(job_id, only_passing=False, limit=None):
    j = store.get_job(job_id)
    if not j or j["kind"] != "signals":
        raise JobError("No such signal check.")
    keys = [q["key"] for q in j["state"]["questions"]]
    rows = store.get_rows(job_id, ["done", "failed", "todo"], limit=limit)
    if not keys:  # job posts only: nothing to check, every company is in
        for r in rows:
            r["stage"] = "done"
    for r in rows:
        r["passes"] = r["stage"] == "done" and passes(r.get("answers"), keys, j["state"]["rule"])
    return j, [r for r in rows if r["passes"]] if only_passing else rows


def passing_domains(job_id):
    _, rows = results(job_id, only_passing=True)
    return [r["domain"] for r in rows]


def answers_by_domain(job_id):
    """{domain: answers} for every checked company, to put the signals on each lead."""
    try:
        _, rows = results(job_id)
    except JobError:
        return {}
    return {r["domain"]: r.get("answers") or {} for r in rows if r["stage"] == "done"}


def summary(job):
    st = job["state"]
    keys = all_keys(st)
    rows = store.get_rows(job["id"], ["done"] if st["questions"] else ["done", "todo"])
    by = {k: {"yes": 0, "no": 0, "unclear": 0, "unchecked": 0} for k in keys}
    via = {"site": 0, "search": 0}
    for r in rows:
        for k in keys:
            a = (r.get("answers") or {}).get(k) or {}
            by[k][a.get("verdict", "unchecked")] = by[k].get(a.get("verdict", "unchecked"), 0) + 1
            if a.get("verdict") == "yes" and a.get("via") in via:
                via[a["via"]] += 1
                break
    qkeys = [q["key"] for q in st["questions"]]
    return {"checked": len(rows), "passing": sum(1 for r in rows if passes(r.get("answers"), qkeys, st["rule"])),
            "by_question": by, "yes_found_on": via, "site_read": sum(1 for r in rows if r.get("site") == "read")}


CSV_BASE = ["domain", "name", "industry", "staff", "linkedin", "passes", "site"]


def csv_text(job_id, only_passing=False):
    import csv, io
    j, rows = results(job_id, only_passing)
    keys = all_keys(j["state"])
    cols = CSV_BASE + [f"{k}{s}" for k in keys for s in ("", "_signal", "_evidence", "_link", "_found_on")]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        out = {c: r.get(c) for c in CSV_BASE}
        for k in keys:
            a = (r.get("answers") or {}).get(k) or {}
            out.update({k: a.get("verdict"), f"{k}_signal": a.get("signal"), f"{k}_evidence": a.get("quote"),
                        f"{k}_link": a.get("url"), f"{k}_found_on": a.get("via")})
        w.writerow(out)
    return buf.getvalue()
