"""POST /api/leads {action, ...} -> result | {error}. Lead search: preview, submit, review, pull, get, list (lib/leads.py)."""
import sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import web  # noqa: E402
import leads  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            body = web.read_json(self)
            fn = leads.ACTIONS.get(body.get("action"))
            if not fn:
                return web.send(self, 404, {"error": f"unknown action {body.get('action')}"})
            return web.send(self, 200, fn(body))
        except leads.LeadError as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
