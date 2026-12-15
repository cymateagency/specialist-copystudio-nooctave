"""Local test server: serves public/ and routes /api/<name> to api/<name>.py, like Vercel does.
Run from the repo root with the same env vars as Vercel set in the shell:  python scripts/dev.py [port]"""
import importlib.util, os, sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODS = {}
KEYS = ("ANTHROPIC_API_KEY", "FATHOM_API_KEY", "AIRTABLE_TOKEN", "GTM_PASSWORD", "DATABASE_URL", "SLACK_WEBHOOK_URL",
        "GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_DRIVE_FOLDER_ID", "GOOGLE_SHARE_DOMAIN", "CLAUDE_MODEL",
        "DISCOLIKE_API_KEY")


def load_saved_keys():
    """Windows: keys saved with setx only reach new shells, so read the missing ones from the user's saved variables."""
    if os.name != "nt":
        return []
    import winreg
    got = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            for n in KEYS:
                if not os.environ.get(n):
                    try:
                        os.environ[n] = winreg.QueryValueEx(k, n)[0]
                        got.append(n)
                    except OSError:
                        pass
    except OSError:
        pass
    return got


def mod(name):
    if name not in MODS:
        spec = importlib.util.spec_from_file_location(f"api_{name}", ROOT / "api" / f"{name}.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        MODS[name] = m
    return MODS[name]


class Dev(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ROOT / "public"), **k)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")  # pages always recheck, so nobody sees an old version
        super().end_headers()

    def do_GET(self):
        name = self.path.split("?")[0].rstrip("/").split("/")[-1]
        if self.path.startswith("/api/") and (ROOT / "api" / f"{name}.py").exists() and hasattr(mod(name).handler, "do_GET"):
            return mod(name).handler.do_GET(self)
        return super().do_GET()

    def do_POST(self):
        name = self.path.split("?")[0].rstrip("/").split("/")[-1]
        if not self.path.startswith("/api/") or not (ROOT / "api" / f"{name}.py").exists():
            return self.send_error(404)
        mod(name).handler.do_POST(self)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    loaded = load_saved_keys()
    if loaded:
        print("Loaded saved keys: " + ", ".join(loaded), flush=True)  # names only, never values
    print(f"http://localhost:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Dev).serve_forever()
