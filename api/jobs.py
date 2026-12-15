"""POST /api/jobs {action, ...}: big list builds, per-lead emails and Smartlead setup (lib/jobs.py).
GET /api/jobs?cron=1: one step of every running job (Vercel cron, with CRON_SECRET)."""
import os, sys, traceback, urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
import web  # noqa: E402
import jobs  # noqa: E402
import listbuild  # noqa: E402
import emailrun  # noqa: E402
import smartsetup  # noqa: E402
import signals  # noqa: E402

KNOWN = (jobs.JobError, listbuild.JobError, emailrun.JobError, smartsetup.SetupError, signals.JobError)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if q.get("cron"):
            secret = os.environ.get("CRON_SECRET")
            if not secret or self.headers.get("Authorization") != f"Bearer {secret}":
                return web.send(self, 401, {"error": "cron only"})
            return web.send(self, 200, jobs.run_due())
        return web.send(self, 404, {"error": "POST only"})

    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            b = web.read_json(self)
            fn = jobs.ACTIONS.get(b.get("action"))
            if not fn:
                return web.send(self, 404, {"error": f"unknown action {b.get('action')}"})
            return web.send(self, 200, fn(b))
        except KNOWN as e:
            return web.send(self, 400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return web.send(self, 500, {"error": f"{type(e).__name__}: {e}"})
