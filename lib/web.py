"""Shared plumbing for the Vercel functions: password check and JSON in/out."""
import hmac, json, os


def read_json(h):
    n = int(h.headers.get("Content-Length") or 0)
    return json.loads(h.rfile.read(n) or b"{}") if n else {}


def send(h, status, obj):
    raw = json.dumps(obj, default=str).encode()
    h.send_response(status)
    h.send_header("Content-Type", "application/json")
    h.send_header("Cache-Control", "no-store")
    h.send_header("Content-Length", str(len(raw)))
    h.end_headers()
    h.wfile.write(raw)


def authorized(h):
    """The team password is off for now (2026-11-30): the site is open. To turn it back on, set GTM_PASSWORD_ON=1 in
    Vercel; then every API call must carry GTM_PASSWORD in x-gtm-key."""
    want = os.environ.get("GTM_PASSWORD") or ""
    if not want or os.environ.get("GTM_PASSWORD_ON") != "1":
        return True
    got = h.headers.get("x-gtm-key") or ""
    return hmac.compare_digest(want.encode(), got.encode())
