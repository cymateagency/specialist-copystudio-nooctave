"""POST /api/sessions {action: create|get|list|update, ...}: a CSM's work on one client (lib/sessions.py)."""
import sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
import web  # noqa: E402
import sessions  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            b = web.read_json(self)
            fn = sessions.ACTIONS.get(b.get("action"))
            if not fn:
                return web.send(self, 404, {"error": f"unknown action {b.get('action')}"})
            return web.send(self, 200, fn(b))
        except sessions.SessionError as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
