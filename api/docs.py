"""POST /api/docs {action: get|set, path, data?, who?}. Team-wide saves for Copy Studio (one document per client),
in the same database as Lead Search (lib/store.py). Only studios/<slug> (Copy Studio) and context/<slug> (Client context) paths are allowed."""
import re, sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import web  # noqa: E402
import store  # noqa: E402

PATH = re.compile(r"^(studios|context|setup|pmf|research)/[a-z0-9-]{1,80}$")


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            body = web.read_json(self)
            path = body.get("path") or ""
            if not PATH.match(path):
                return web.send(self, 400, {"error": "bad path"})
            if body.get("action") == "get":
                d = store.get_doc(path)
                return web.send(self, 200, {"exists": bool(d), **(d or {}), "db": store.status()})
            if body.get("action") == "set":
                if not isinstance(body.get("data"), dict):
                    return web.send(self, 400, {"error": "data must be an object"})
                store.set_doc(path, body["data"], body.get("who") or "")
                return web.send(self, 200, {"ok": True, "db": store.status()})
            if body.get("action") == "clear":  # Start over: keep a backup, then remove
                d = store.get_doc(path)
                if d:
                    store.set_doc(f"trash/{path}-{int(__import__('time').time())}", d.get("data") or {}, body.get("who") or "")
                    store.delete_doc(path)
                return web.send(self, 200, {"ok": True, "cleared": bool(d)})
            return web.send(self, 404, {"error": "action must be get, set or clear"})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
