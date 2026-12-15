"""POST /api/clients {action, ...}: the engine's own client list (lib/clients.py). Any client, no Airtable.
  list                                         -> {clients: [{name, website, notes, has_smartlead_key}]}
  get   {name}                                 -> {client: {...} | null}
  save  {name, website?, smartlead_key?, notes?, who?} -> {client}   (the key is checked against Smartlead first)
  remove_key {name}                            -> {client}
The Smartlead key is write-only: it is never returned."""
import sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import web  # noqa: E402
import clients  # noqa: E402


def check_key(k):
    import common
    st, js = common.http("GET", f"https://server.smartlead.ai/api/v1/campaigns/?api_key={k}", timeout=30)
    if st != 200:
        raise clients.ClientError(f"Smartlead didn't accept that API key (HTTP {st}). Copy it again from Smartlead > Settings > API key.")
    return len(js) if isinstance(js, list) else 0


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            b = web.read_json(self)
            a = b.get("action")
            if a == "list":
                return web.send(self, 200, {"clients": clients.list_()})
            if a == "get":
                return web.send(self, 200, {"client": clients.get(b.get("name"))})
            if a == "save":
                k = (b.get("smartlead_key") or "").strip()
                n = check_key(k) if k else None
                c = clients.save(b.get("name"), b.get("website"), k or None, b.get("notes"), b.get("who") or "", b.get("checklist"))
                return web.send(self, 200, {"client": c, **({"smartlead_campaigns": n} if k else {})})
            if a == "remove_key":
                return web.send(self, 200, {"client": clients.remove_key(b.get("name"), b.get("who") or "")})
            return web.send(self, 404, {"error": f"unknown action {a}"})
        except clients.ClientError as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
