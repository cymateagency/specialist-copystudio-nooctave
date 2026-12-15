"""Static copy, filled per lead with plain merge fields. No AI, no research, no credits.

The copy may use only these merge fields: {{first_name}}, {{company_name}}, {{title}}, {{city}}
(plus {{sender_first_name}}, which Smartlead fills with the sender's name). render() fills them from a lead row;
anything missing falls back to a neutral phrase and is reported, so the CSM sees which leads read oddly.
"""
import re

ALLOWED = ("first_name", "company_name", "title", "city")
SENDER = "sender_first_name"
FALLBACK = {"first_name": "there", "company_name": "your team", "title": "your role", "city": "your area"}
ALIAS = {"firstname": "first_name", "first": "first_name", "name": "first_name", "company": "company_name",
         "companyname": "company_name", "job_title": "title", "jobtitle": "title", "location": "city"}
TAG = re.compile(r"\{\{\s*([A-Za-z_ ]+?)\s*\}\}")
SUFFIX = re.compile(r"[,\s]+(inc|llc|ltd|limited|corp|corporation|co|gmbh|plc|pllc|lp|llp)\.?$", re.I)


def norm(tag):
    t = tag.strip().lower().replace(" ", "_")
    return ALIAS.get(t.replace("_", ""), ALIAS.get(t, t))


def unknown(text):
    """Merge tags in the copy that aren't allowed (e.g. {{personalization}}): they would reach the lead unfilled."""
    return sorted({m.group(1).strip() for m in TAG.finditer(text or "") if norm(m.group(1)) not in ALLOWED + (SENDER,)})


def clean_company(name):
    n = SUFFIX.sub("", (name or "").strip()).strip()
    return n


def values(lead):
    city = (lead.get("city") or (lead.get("location") or "").split(",")[0]).strip()
    first = (lead.get("first") or lead.get("first_name") or "").strip().split(" ")[0]
    if first and (first.islower() or first.isupper()):
        first = first.capitalize()  # "JOHN" / "john" -> "John"; "McKenzie" stays as written
    return {"first_name": first,
            "company_name": clean_company(lead.get("company") or lead.get("company_name")),
            "title": (lead.get("title") or "").strip(),
            "city": city}


def render(text, lead):
    """(filled text, [fields that fell back]). {{sender_first_name}} is left for Smartlead."""
    v, missing = values(lead), []

    def sub(m):
        k = norm(m.group(1))
        if k == SENDER:
            return "{{sender_first_name}}"
        if k not in ALLOWED:
            missing.append(m.group(1).strip())
            return m.group(0)
        if not v.get(k):
            missing.append(k)
            return FALLBACK[k]
        return v[k]
    out = TAG.sub(sub, text or "")
    out = re.sub(r"\bHey there there\b", "Hey there", out)
    return out, sorted(set(missing))
