"""POST /api/research {action, client, ...}: the client research that replaces Octave (lib/research.py).
  market   {client, profile, website, mode: quick|deep|thorough} -> {brief, mode, site_read, searches, usage, seconds}
  strategy {client, profile, brief}                      -> {text, campaigns: [3, each with lead_spec], usage}
Both are saved for the team at research/<client slug> (lib/store.py), so Copy Studio reads them."""
import re, sys, time, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "2-lead-list"))  # aiark_payload: headcount presets for the lead spec
import web  # noqa: E402
import store  # noqa: E402
import research  # noqa: E402
import anthropic  # noqa: E402


def slug(s):
    return (re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:80]) or "untitled"


def save(client, part, value, who):
    path = "research/" + slug(client)
    d = (store.get_doc(path) or {}).get("data") or {}
    d.update({"client": client, part: value, f"{part}_at": int(time.time() * 1000)})
    if part == "market":
        d.pop("strategy", None)
    if part in ("market", "strategy"):
        d.pop("picked", None)  # a pick made from older research no longer applies  # a strategy built on older research is stale
    store.set_doc(path, d, who or "")
    return d


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            b = web.read_json(self)
            a, client = b.get("action"), (b.get("client") or "").strip()
            if not client:
                return web.send(self, 400, {"error": "Pick a client first."})
            if a == "market":
                out = research.market(b.get("profile"), client, (b.get("website") or "").strip(), b.get("mode") or "quick")
                save(client, "market", out, b.get("who"))
                return web.send(self, 200, out)
            if a == "strategy":
                out = research.strategy(b.get("profile"), b.get("brief"), client, bool(b.get("thorough")), b.get("history") or "")
                for c in out["campaigns"]:
                    c["lead_spec"] = research.lead_spec(c.get("filters"))
                save(client, "strategy", out, b.get("who"))
                return web.send(self, 200, out)
            if a == "pick":  # the campaign chosen to run: shared by Lead Search and Copy Studio
                d = (store.get_doc("research/" + slug(client)) or {}).get("data") or {}
                cs = (d.get("strategy") or {}).get("campaigns") or []
                i = int(b.get("index") or 0)
                if not 0 <= i < len(cs):
                    return web.send(self, 400, {"error": "Find the best campaign first."})
                d["picked"] = {"index": i, "name": cs[i].get("name"), "from": b.get("from") or "", "by": b.get("who") or "",
                               "at": int(time.time() * 1000)}
                store.set_doc("research/" + slug(client), d, b.get("who") or "")
                return web.send(self, 200, {"picked": d["picked"]})
            if a == "get":
                d = store.get_doc("research/" + slug(client))
                return web.send(self, 200, {"exists": bool(d), **((d or {}).get("data") or {})})
            return web.send(self, 404, {"error": f"unknown action {a}"})
        except research.ResearchError as e:
            return web.send(self, 400, {"error": str(e)})
        except anthropic.RateLimitError:
            return web.send(self, 429, {"error": "Too many Claude calls right now. Try again in a minute."})
        except anthropic.APIStatusError as e:
            return web.send(self, 502, {"error": f"Claude API error {e.status_code}: {e.message}"})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
