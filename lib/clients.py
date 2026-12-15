"""The engine's own client list: any client, no Airtable, no Octave.

A client is a name and a website, plus anything the CSM chose to give up front: the client's Smartlead API key
(only needed to read past campaigns, skip people already contacted, and build the Smartlead campaign) and notes.
Saved in the team database at clients/<slug>. The Smartlead key is never sent back to a browser.
"""
import re, time

import store

PREFIX = "clients/"


class ClientError(Exception):
    pass


def slug(s):
    return (re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:80]) or ""


def clean_site(url):
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://", "", u).removeprefix("www.").split("/")[0]
    return u


def _doc(name):
    d = store.get_doc(PREFIX + slug(name)) if slug(name) else None
    return (d or {}).get("data")


def public(c):
    """What a browser may see: never the key itself."""
    if not c:
        return None
    return {"name": c.get("name"), "website": c.get("website") or "", "notes": c.get("notes") or "",
            "has_smartlead_key": bool(c.get("smartlead_key")), "checklist": c.get("checklist") or {}, "created_by": c.get("created_by"), "updated_at": c.get("updated_at")}


def get(name):
    return public(_doc(name))


def list_():
    rows = store.q("SELECT path FROM docs WHERE path LIKE ?", (PREFIX + "%",))
    out = []
    for r in rows:
        d = (store.get_doc(r["path"]) or {}).get("data") or {}
        if d.get("name"):
            out.append(public(d))
    return sorted(out, key=lambda c: c["name"].lower())


def save(name, website=None, smartlead_key=None, notes=None, who="", checklist=None):
    """Create or update. A field left as None keeps what was saved; an empty Smartlead key keeps the saved one
    (pass clear_key through remove_key() to drop it)."""
    name = (name or "").strip()
    if not slug(name):
        raise ClientError("Write the client's name.")
    d = _doc(name) or {"name": name, "created_by": who, "created_at": time.time()}
    d["name"] = name
    if website is not None:
        d["website"] = clean_site(website)
    if notes is not None:
        d["notes"] = notes.strip()
    if smartlead_key:
        d["smartlead_key"] = smartlead_key.strip()
    if isinstance(checklist, dict):  # Wesley's ship checklist: pain, outcome (with a number), what we do, case study
        d["checklist"] = {k: str(checklist.get(k) or "").strip()[:300] for k in ("pain", "outcome", "what_we_do", "case_study")}
        if str(checklist.get("followups") or "").strip() in ("1", "2"):  # how many follow ups the CSM picked
            d["checklist"]["followups"] = str(checklist["followups"]).strip()
    d["updated_at"], d["updated_by"] = time.time(), who
    store.set_doc(PREFIX + slug(name), d, who)
    return public(d)


def remove_key(name, who=""):
    d = _doc(name)
    if d and d.pop("smartlead_key", None):
        store.set_doc(PREFIX + slug(name), d, who)
    return public(d)


def smartlead_key(name):
    k = (_doc(name) or {}).get("smartlead_key")
    if not k:
        raise ClientError(f"No Smartlead API key for {name} yet. Add it on the Client page (Smartlead > Settings > API key). "
                          "It's only needed to read their past campaigns, skip people they already emailed, and build the campaign.")
    return k
