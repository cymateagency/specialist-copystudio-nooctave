"""Each lead's Email 1: the approved Copy Studio email (static copy) with its merge fields filled from the lead row.

No AI and no per-lead research: {{first_name}}, {{company_name}}, {{title}} and {{city}} are filled (lib/merge.py), so
every lead in a variant gets the same email apart from those fields. A background job (lib/jobs.py) over the
deliverable leads of a list job:
  sample    the first 5 leads, every variant: the CSM reads them (Cymate rule: 5+ examples before the client's copy runs)
  waiting   until the CSM approves the sample
  write     the rest (instant, no credits)
  done      every lead has its emails; a lead whose copy holds a merge tag that isn't allowed fails and can be retried

mode "all": every lead gets Short A and Short B, so Smartlead A/B/C tests them (3 emails per lead).
mode "rotate": each lead gets one of the three in turn (1 email per lead, a third of the cost); the Variant field says which.
The copy is a snapshot taken when the job starts, so later edits in Copy Studio don't change a running job.
"""
import re, time
from pathlib import Path

import store
import merge

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = 5
WORKERS = 200  # rows filled per step: no network calls, so a step is fast
CREDITS_PER_EMAIL = 0


class JobError(Exception):
    pass


def snapshot(studio):
    """The parts of a Copy Studio save the job needs."""
    variants = []
    for v in studio.get("variants") or []:
        if v.get("id") == "M" or v.get("tag") == "MEDIUM":  # Medium dropped Dec 8
            continue
        x = (v.get("versions") or [{}])[v.get("current") or 0] or {}
        if x.get("email1"):
            variants.append({"id": v.get("id"), "tag": v.get("tag"), "len": v.get("len"), "subject": x.get("subject") or "",
                             "subject_alts": x.get("subject_alts") or [], "email1": x["email1"]})
    fu = studio.get("fu") or {}
    followups = ((fu.get("versions") or [{}])[fu.get("current") or 0] or {}).get("followups") or []
    brief = (studio.get("plan") or {}).get("brief") or ""
    if not variants:
        raise JobError("Copy Studio has no Email 1 for this client yet. Write and approve the copy first.")
    bad = sorted({t for v in variants for t in merge.unknown(v["subject"] + "\n" + v["email1"])})
    if bad:
        raise JobError("The copy uses merge fields this engine doesn't fill: " + ", ".join("{{%s}}" % t for t in bad)
                       + ". Only {{first_name}}, {{company_name}}, {{title}} and {{city}} are allowed. Fix the copy in Copy Studio first.")
    return {"variants": variants, "followups": [{"delay_days": f.get("delay_days") or 3, "body": f.get("body") or ""} for f in followups],
            "brief": brief, "prefs": studio.get("prefs") or []}


def plan(n_leads, mode, n_variants=2):
    emails = n_leads * (n_variants if mode == "all" else 1)
    return {"leads": n_leads, "emails": emails, "credits": 0, "hours": 0}


def rows_from(list_rows):
    keep = ("aiark_id", "first", "last", "title", "company", "domain", "website", "linkedin", "location", "industry", "staff",
            "email", "email_source", "verify", "segment", "signals")
    return [{k: r.get(k) for k in keep} for r in list_rows]


def todo(r, st):
    """Variant ids this lead still needs."""
    ids = [v["id"] for v in st["copy"]["variants"]]
    want = ids if st["mode"] == "all" else [ids[r["idx"] % len(ids)]]
    done = r.get("emails") or {}
    return [i for i in want if not (done.get(i) or {}).get("body")]


# ---------- one email (replaceable in tests) ----------

def run_agent(client, variant, lead, brief, prefs):
    """The approved email for this variant, merge fields filled from the lead: {subject, body, missing} or {error}."""
    bad = merge.unknown(variant["subject"] + "\n" + variant["email1"])
    if bad:
        return {"error": "copy holds merge fields that aren't allowed: " + ", ".join(bad)}
    subject, m1 = merge.render(variant["subject"], lead)
    body, m2 = merge.render(variant["email1"], lead)
    missing = sorted(set(m1 + m2))
    return {"subject": subject, "body": body, "flags": [f"no {k}: used the fallback" for k in missing], "confidence": "static"}


# ---------- steps ----------

def step(job, budget=200):
    st, t0 = job["state"], time.time()
    if job["stage"] == "waiting":
        return job
    sample = job["stage"] == "sample"
    while time.time() - t0 < budget:
        rows = store.get_rows(job["id"], ["todo"], limit=WORKERS, due=True)
        if sample:
            rows = [r for r in rows if r["idx"] < SAMPLE]
        if not rows:
            break
        _write(job, rows)
        if sample:
            break
    left = store.get_rows(job["id"], ["todo"], limit=1 if not sample else SAMPLE)
    if sample and not [r for r in left if r["idx"] < SAMPLE]:
        job["stage"] = "waiting"   # the CSM reads the sample before the rest is paid for
    elif not sample and not left:
        job["stage"], job["status"] = "done", "done"
    return job


def _write(job, rows):
    st, client = job["state"], job["client"]
    variants = {v["id"]: v for v in st["copy"]["variants"]}
    tasks = [(r, vid) for r in rows for vid in todo(r, st)]

    def one(t):
        r, vid = t
        try:
            return r, vid, run_agent(client, variants[vid], r, st["copy"]["brief"], st["copy"]["prefs"])
        except Exception as e:  # noqa: BLE001
            return r, vid, {"error": f"{type(e).__name__}: {e}"[:300]}
    results = [one(t) for t in tasks]
    for r, vid, res in results:
        r.setdefault("emails", {})
        if res.get("error") or not res.get("body") or res.get("hard_fails"):
            r["emails"][vid] = {"error": res.get("error") or "; ".join(res.get("hard_fails") or []) or "empty email", "body": "",
                                "draft": res.get("body") or ""}
        else:
            r["emails"][vid] = {k: res.get(k) for k in ("subject", "body", "confidence", "flags")}
    for r in rows:
        missing = todo(r, st)
        failed = [v for v in missing if (r.get("emails") or {}).get(v, {}).get("error")]
        r["stage"] = "failed" if failed else ("done" if not missing else "todo")
    store.set_rows(job["id"], rows)
    store.checkpoint(job)


def retry_failed(job):
    rows = store.get_rows(job["id"], ["failed"])
    for r in rows:
        for vid, e in list((r.get("emails") or {}).items()):
            if e.get("error"):
                r["emails"].pop(vid)
        r["stage"] = "todo"
    store.set_rows(job["id"], rows)
    if rows and job["stage"] == "done":
        job["stage"], job["status"] = "write", "running"
    return len(rows)


NO_LINK_DOT = "\u2024"   # one dot leader: looks like "." but no email client turns it into a link
DOMAIN_RE = re.compile(r"(?:https?://)?(?:www\.)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,})(?![a-z0-9-])", re.I)
PLAIN_DOMAIN = re.compile(r"(?<![\w-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?![\w-])", re.I)  # a domain still written with a real dot


def no_links(text):
    """Every domain, URL or email address with the dots swapped for the one dot leader (and http://, www. dropped),
    so Smartlead never sends a link. Applies to every email the terminal uploads: Email 1, subjects, follow ups, the
    subsequence and the signature."""
    return DOMAIN_RE.sub(lambda m: m.group(1).replace(".", NO_LINK_DOT), text or "")


def body_html(text, sender="%sender-firstname%"):
    """Plain-text email -> clean Smartlead HTML: one <div> per line, <br> between paragraphs. No links (no_links)."""
    import html
    text = no_links((text or "").replace("\r\n", "\n").replace("{{sender_first_name}}", sender).strip())
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    return "<br>".join("".join(f"<div>{html.escape(ln.strip(), quote=False)}</div>" for ln in p.split("\n") if ln.strip()) for p in paras)
