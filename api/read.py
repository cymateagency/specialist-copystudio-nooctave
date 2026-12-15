"""POST /api/read {action, ...}: read what the CSM points at (lib/reader.py).
  links   {text | urls, fresh?}  -> {pages: [{url, title, text, pages?, error?}]}   links and bare domains in any text box
  file    {name, data (base64)}  -> {name, chars, text, note?}                       uploaded onboarding forms and matrices (PDF, .docx, text)
  sources {client}               -> {client, website, site, calls, errors}            what we hold on a client
  calls   {ids}                  -> {calls: [{id, transcript | error}]}              Fathom transcripts
"""
import sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import web  # noqa: E402
import reader  # noqa: E402


def sources(client):
    """What we hold on any client, without Airtable: the client as saved here (website, notes), its website read
    now, and its calls in Fathom (title contains the client name; optional)."""
    import clients
    c = clients.get(client) or {}
    out, errors = {"client": client, "known": bool(c), "website": c.get("website") or "", "notes": c.get("notes") or None,
                   "has_smartlead_key": bool(c.get("has_smartlead_key")), "form": None, "recaps": [], "calls": [], "site": None}, {}
    if out["website"]:
        try:
            p = reader.read_page("https://" + out["website"])
            if p.get("error"):
                errors["site"] = p["error"]
            else:
                out["site"] = {"url": p.get("url"), "title": p.get("title"), "text": (p.get("text") or "")[:12000],
                               "pages": [{"url": x.get("url"), "text": (x.get("text") or "")[:3000]} for x in (p.get("pages") or [])[:3]]}
        except Exception as e:  # noqa: BLE001
            errors["site"] = f"{type(e).__name__}: {e}"
    try:
        out["calls"] = reader.fathom_calls(client)
    except reader.ReadError as e:
        errors["calls"] = str(e)
    except Exception as e:  # noqa: BLE001
        errors["calls"] = f"{type(e).__name__}: {e}"
    out["errors"] = errors
    return out


def calls(ids):
    res = []
    for i in (ids or [])[:6]:
        try:
            res.append({"id": i, "transcript": reader.fathom_transcript(i)[:60000]})
        except reader.ReadError as e:
            res.append({"id": i, "error": str(e)})
    return {"calls": res}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            b = web.read_json(self)
            a = b.get("action")
            if a == "links":
                return web.send(self, 200, reader.read_links(b.get("text"), b.get("urls"), bool(b.get("fresh"))))
            if a in ("pdf", "file"):
                return web.send(self, 200, reader.read_pdf(str(b.get("name") or "file.pdf"), b.get("data") or ""))
            if a == "sources":
                if not (b.get("client") or "").strip():
                    return web.send(self, 400, {"error": "Pick a client first."})
                return web.send(self, 200, sources(b["client"].strip()))
            if a == "calls":
                return web.send(self, 200, calls(b.get("ids")))
            return web.send(self, 404, {"error": f"unknown action {a}"})
        except reader.ReadError as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
