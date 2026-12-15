"""The copy checks Copy Studio runs on the emails (public/copy.html qa() and the checklist), in Python, so the Claude Code
terminal (scripts/terminal.py lint) holds copy to exactly the same rules as the website.

Every campaign gets two short Email 1s (Short A and Short B, no Medium since Dec 8) and 1 or 2 shared follow ups. The copy
is static: only {{first_name}}, {{company_name}}, {{title}}, {{city}} and {{sender_first_name}} change per lead.
"bad" flags block saving; "warn" flags are for the CSM to judge. Keep this in step with qa() in public/copy.html."""
import re

LIMIT = 80                 # words per Email 1 (Wesley, Nov 30: short beats medium)
FU_LIMIT = [50, 40]        # follow up 1, follow up 2
MERGE_OK = ["first_name", "company_name", "title", "city", "sender_first_name"]
TAGS = ["SHORT A", "SHORT B"]

BANNED = re.compile(r"\b(leverag\w*|synerg\w*|solutions?|streamlin\w*|optimi[sz]\w*|robust|seamless\w*|revolutionary|game.?changer|cutting.?edge|best.in.class|leading provider|unlock\w*|empower\w*|elevat\w*|holistic|ecosystem|scalable|transform\w*|journey|common thread|move the needle|impressive|amazing|awesome|incredible|impactful|hope this (?:email )?finds you)\b", re.I)
SPAM = re.compile(r"[$€£]|!{2,}|\b\d+% off\b|\b(?:free|risk[ -]free|no cost|at no cost|no obligation|no strings attached|bonus|gift|prize|winner|congratulations|cash|make money|extra income|earn|profits?|cheap|discount|lowest price|best price|special offer|exclusive (?:deal|offer)|limited time|act now|urgent|hurry|last chance|expires?|don'?t miss|today only|order now|buy now|click (?:here|below)|sign up|subscribe|apply now|call now|guarantee[ds]?|no risk|satisfaction|double your|triple your|skyrocket|miracle|unbelievable|once in a lifetime|opportunity|this (?:is|isn'?t) (?:not )?spam|dear friend|you'?ve been selected|verify your|password)\b", re.I)
GENERIC = re.compile(r"\b(?:buyers?|end users?|prospects|stakeholders)\b", re.I)
NUM = re.compile(r"\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|hundred|thousand|million|double[ds]?|twice|triple[ds]?|half)\b", re.I)
US = re.compile(r"\b(we|we've|we're|our|us)\b", re.I)


def syl(w):
    w = re.sub(r"[^a-z]", "", w.lower())
    if not w:
        return 0
    if len(w) <= 3:
        return 1
    w = re.sub(r"^y", "", re.sub(r"(?:[^laeiouy]es|ed|[^laeiouy]e)$", "", w))
    m = re.findall(r"[aeiouy]{1,2}", w)
    return len(m) or 1


def bad_merge(t):
    seen = []
    for m in re.finditer(r"\{\{\s*([^}]+?)\s*\}\}", t or ""):
        x = m.group(1).strip().lower()
        if x not in MERGE_OK and x not in seen:
            seen.append(x)
    return seen


def _sentences(t):
    return [x for x in re.split(r"(?<=[.?!])\s+|\n+", t) if x.strip()]


def qa(body, subject="", first=True, client="", limit=None, what_we_do=""):
    """Flags for one email: [(level, text)], plus words and reading grade. first: an Email 1 (not a follow up)."""
    f, b = [], body or ""
    words = len(b.split())
    text = re.sub(r"\{\{[^}]+\}\}", "x", re.sub(r"^\s*(hey|hi|hello)\b[^,\n]*,", "", b, flags=re.I))
    sents = [s.strip() for s in re.split(r"[.?!]+\s|\n+", text) if len(s.strip().split()) > 2]
    ws = text.split()
    grade = max(0, 0.39 * (len(ws) / len(sents)) + 11.8 * (sum(syl(w) for w in ws) / len(ws)) - 15.59) if sents and ws else 0
    longest = max([len(s.split()) for s in sents if not (re.match(r"not sure if\b", s, re.I) and len(s.split()) <= 30)] or [0])
    bm = bad_merge(b + " " + (subject or ""))
    if bm:
        f.append(("bad", "merge field not allowed: " + ", ".join("{{%s}}" % x for x in bm)))
    if re.search(r" [-–—] |[–—]", b):
        f.append(("bad", "dash"))
    if re.search(r"https?://|www\.", b, re.I):
        f.append(("bad", "link"))
    if re.search(r"\b(really|very|extremely|incredibly|super|truly|absolutely)\b", b, re.I):
        f.append(("warn", "intensifier"))
    if first and not re.match(r"^\s*(hey\s+)?\{\{first_name\}\},", b, re.I):
        f.append(("warn", "doesn't open with {{first_name}}"))
    jw = sorted({m.group(0).lower() for m in BANNED.finditer(b)})
    if jw:
        f.append(("bad", "jargon: " + ", ".join(jw)))
    if subject and subject != subject.lower() and "{{" not in subject:
        f.append(("warn", "subject not lowercase"))
    if longest > 20:
        f.append(("warn", f"{longest} word sentence (keep under 20)"))
    if first and not re.search(r"not sure if\b", b, re.I):
        f.append(("warn", 'no "not sure if [pain]" core line'))
    if first:  # Wesley, Dec 2: the first sentence after the greeting is their pain; at most two sentences are about us
        body1 = re.sub(r"^\s*(hey|hi|hello)\b[^,\n]*,\s*", "", re.sub(r"^\s*(hey|hi|hello)?\s*\{\{first_name\}\},?\s*", "", b, flags=re.I), flags=re.I).strip()
        s1 = re.split(r",?\s+but\s+", (re.split(r"(?<=[.?!])\s+|\n+", body1) or [""])[0], maxsplit=1, flags=re.I)[0]
        if (not re.search(r"not sure if|correct me if|let me know if", s1, re.I) or re.search(r"\b(we|we've|we're|our|haven't met)\b", s1, re.I)
                or (client and client.lower() in s1.lower())):
            f.append(("bad", "doesn't open with their pain"))
        us = sum(1 for x in _sentences(body1) if US.search(x) or (client and client.lower() in x.lower()))
        if us > 2:
            f.append(("warn", f"{us} sentences about us (keep it to 2)"))
    what = re.sub(r"^(with|by|through|using)\s+", "", (what_we_do or "").strip(), flags=re.I)
    if first and what and len(what.split()) <= 5 and what.lower() not in b.lower():
        f.append(("warn", f'core line doesn\'t say "{what}"'))
    if re.search(r"not sure if\b[^.?!\n]*on your radar", b, re.I):
        f.append(("warn", '"on your radar" in the problem line'))
    if b.strip() and not NUM.search(text):
        f.append(("warn", "no number: say the offer with its number"))
    sp = sorted({m.group(0).lower() for m in list(SPAM.finditer(subject or "")) + list(SPAM.finditer(b))})
    if sp:
        f.append(("bad", "spam words: " + ", ".join(sp)))
    if re.search(r"\b(we|we'?ll|we can|we will|i'?ll|i can)\s+(help|get|bring|add|make|book|grow)\s+you\b|\byou'?ll (add|get|see|make|grow)\b", b, re.I):
        f.append(("warn", 'promises the reader: say what we did for others ("we help teams ...", "this has helped teams like yours ...")'))
    if re.search(r"%|\bper ?cent\b", (subject or "") + " " + b, re.I):
        f.append(("bad", "percentage: say a real number (meetings, deals, revenue), not a %"))
    gw = sorted({m.group(0).lower() for m in GENERIC.finditer(b)})
    if gw:
        f.append(("warn", "use their industry's word, not: " + ", ".join(gw)))
    vague = re.search(r"\b(sets? up and runs?|builds? and fix(es)?|for big brands|help(s|ed)? (you |companies |teams )?(grow|with (the|your|their) \w+[.?,]))", b, re.I)
    if vague:
        f.append(("warn", f'vague offer: "{vague.group(0).rstrip(".?,")}"'))
    svc = next((x for x in re.split(r"(?<=[.?!])\s+|\n+", text) if re.search(r"\b(we|we're|we've|our team|my company)\b", x, re.I)
                and x.count(",") >= 2 and re.search(r"\band\b", x, re.I) and not re.match(r"not sure if", x.strip(), re.I)), None)
    if svc:
        f.append(("warn", f'describes the service: "{svc.strip()[:60]}"'))
    if first and re.search(r"not sure if\b[^.?!\n]*\b(skipping|not sending|not doing|paying (an|for)|using)\b", b, re.I):
        f.append(("warn", "pain reads like an action: say the result they're missing"))
    if limit and words > limit:
        f.append(("bad", f"{words} words (limit {limit})"))
    return {"flags": [{"level": k, "text": t} for k, t in f], "words": words, "grade": round(grade, 1), "limit": limit}


def checklist(ck):
    """Wesley's ship checklist (Dec 2): pain, outcome with a real number, what we do in 1 to 5 words; case study optional."""
    ck = ck or {}
    wd = len(re.sub(r"^(with|by|through|using)\s+", "", str(ck.get("what_we_do") or "").strip(), flags=re.I).split())
    out = str(ck.get("outcome") or "")
    items = [
        {"k": "pain", "ok": bool(str(ck.get("pain") or "").strip()), "why": "the one result the reader is missing"},
        {"k": "outcome", "ok": bool(NUM.search(out)) and not re.search(r"%|per ?cent", out, re.I),
         "why": "an actual number (e.g. 20 to 40 meetings a month), not a percentage"},
        {"k": "what_we_do", "ok": 1 <= wd <= 5, "why": f"{wd} words: keep it to 1 to 5" if wd > 5 else "one to five words"},
        {"k": "case_study", "ok": bool(str(ck.get("case_study") or "").strip()), "optional": True, "why": "optional"},
    ]
    return {"items": items, "ship": all(i["ok"] or i.get("optional") for i in items)}


def lint(copy):
    """copy: {client, checklist, emails: [{tag, subject, body}], followups: [{delay_days, body}]} ->
    per email flags, the checklist, blocking problems and ok (nothing blocking and the checklist ships)."""
    client = (copy.get("client") or "").strip()
    what = str((copy.get("checklist") or {}).get("what_we_do") or "")
    out = {"emails": [], "followups": []}
    emails = copy.get("emails") or []
    tags = [str(e.get("tag") or "").upper() for e in emails]
    problems = []
    if sorted(tags) != sorted(TAGS):
        problems.append(f"write exactly two Email 1s tagged {' and '.join(TAGS)} (got {', '.join(tags) or 'none'}); there is no Medium")
    for e in emails:
        r = qa(e.get("body"), e.get("subject") or "", True, client, LIMIT, what)
        if not (e.get("subject") or "").strip():
            r["flags"].append({"level": "bad", "text": "no subject"})
        out["emails"].append({"tag": e.get("tag"), **r})
    fus = copy.get("followups") or []
    if not 1 <= len(fus) <= 2:
        problems.append("write 1 or 2 follow ups")
    for i, fu in enumerate(fus):
        out["followups"].append({"n": i + 1, **qa(fu.get("body"), "", False, client, FU_LIMIT[min(i, 1)])})
    out["checklist"] = checklist(copy.get("checklist"))
    bad = [f"{x.get('tag') or 'follow up %s' % x.get('n')}: {fl['text']}" for x in out["emails"] + out["followups"]
           for fl in x["flags"] if fl["level"] == "bad"]
    if not out["checklist"]["ship"]:
        problems.append("checklist incomplete: " + ", ".join(i["k"] for i in out["checklist"]["items"] if not (i["ok"] or i.get("optional"))))
    out["blocking"] = problems + bad
    out["ok"] = not out["blocking"]
    return out
