"""POST /api/tool {tool, input} -> {payload} | {error}. Runs one Copy Studio bridge tool server side.
Keys come from Airtable (AIRTABLE_TOKEN) exactly as on a laptop; no tool ever returns a key."""
import sys, traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy" / "studio"))
import web  # noqa: E402
import bridge  # noqa: E402

sys.stdout = sys.__stdout__  # bridge.py points stdout at stderr for its stdio protocol; not needed here

BLOCKED = {"pipeline_run"}  # reads runs/ on a laptop; nothing there on the server


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            body = web.read_json(self)
            name, args = body.get("tool"), body.get("input") or {}
            if name in BLOCKED or name not in bridge.TOOLS:
                return web.send(self, 404, {"error": f"unknown tool {name}"})
            return web.send(self, 200, {"payload": bridge.TOOLS[name][0](args)})
        except bridge.ToolError as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
