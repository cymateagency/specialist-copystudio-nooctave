"""POST /api/gdoc {action, ...} -> Google Docs for client review, through a Google service account.
  create   {title, html | text, share: [emails]} -> {id, url, title}   (doc in GOOGLE_DRIVE_FOLDER_ID, shared as commenter)
  update   {doc_id, text}                 -> {id, url}          (replaces the doc's text, comments stay)
  comments {doc_id}                       -> {comments: [{content, quoted, author, resolved, replies}]}
Env: GOOGLE_SERVICE_ACCOUNT_JSON (the key file's JSON), GOOGLE_DRIVE_FOLDER_ID (a folder in a shared drive the
service account belongs to: service accounts have no storage of their own), optional GOOGLE_SHARE_DOMAIN
(e.g. cymate.io: everyone there can edit)."""
import html, json, os, sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import web  # noqa: E402

DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
SCOPES = ["https://www.googleapis.com/auth/drive"]
_session = None


def session():
    global _session
    if _session is None:
        raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        if not raw:
            raise RuntimeError("Google Docs isn't set up yet: add GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_DRIVE_FOLDER_ID in Vercel.")
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession
        creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
        _session = AuthorizedSession(creds)
    return _session


def to_html(text):
    """Plain copy -> simple HTML Drive converts into a Google Doc: each block is a paragraph, variation names bold."""
    out = []
    for block in text.split("\n\n"):
        lines = [html.escape(l) for l in block.split("\n")]
        if lines and lines[0].strip() in ("SHORT A", "SHORT B", "MEDIUM"):
            out.append(f"<h2>{lines[0]}</h2>")
            lines = lines[1:]
        if lines:
            out.append("<p>" + "<br>".join(lines) + "</p>")
    return "<html><body>" + "\n".join(out) + "</body></html>"


def multipart(meta, body_html):
    b = "gtmterminalboundary"
    data = (f"--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
            f"--{b}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n{body_html}\r\n--{b}--").encode("utf-8")
    return data, f"multipart/related; boundary={b}"


def check(r):
    if r.status_code >= 300:
        try:
            msg = r.json().get("error", {}).get("message")
        except ValueError:
            msg = r.text[:300]
        raise RuntimeError(f"Google said {r.status_code}: {msg}")
    return r.json() if r.content else {}


def create(body):
    folder = os.environ.get("GOOGLE_DRIVE_FOLDER_ID")
    if not folder:
        raise RuntimeError("Add GOOGLE_DRIVE_FOLDER_ID (a shared drive folder the service account can edit) in Vercel.")
    s = session()
    meta = {"name": body.get("title") or "Cold email copy for review", "mimeType": "application/vnd.google-apps.document", "parents": [folder]}
    data, ctype = multipart(meta, body.get("html") or to_html(body.get("text") or ""))
    f = check(s.post(f"{UPLOAD}/files?uploadType=multipart&supportsAllDrives=true&fields=id,name,webViewLink",
                     data=data, headers={"Content-Type": ctype}))
    for email in body.get("share") or []:
        check(s.post(f"{DRIVE}/files/{f['id']}/permissions?supportsAllDrives=true&sendNotificationEmail=true",
                     json={"type": "user", "role": "commenter", "emailAddress": email}))
    dom = os.environ.get("GOOGLE_SHARE_DOMAIN")
    if dom:
        check(s.post(f"{DRIVE}/files/{f['id']}/permissions?supportsAllDrives=true",
                     json={"type": "domain", "role": "writer", "domain": dom}))
    return {"id": f["id"], "title": f.get("name"), "url": f.get("webViewLink") or f"https://docs.google.com/document/d/{f['id']}/edit"}


def update(body):
    doc = body.get("doc_id")
    if not doc:
        raise RuntimeError("doc_id is required")
    f = check(session().patch(f"{UPLOAD}/files/{doc}?uploadType=media&supportsAllDrives=true&fields=id,webViewLink",
                              data=(body.get("html") or to_html(body.get("text") or "")).encode("utf-8"), headers={"Content-Type": "text/html; charset=UTF-8"}))
    return {"id": f["id"], "url": f.get("webViewLink") or f"https://docs.google.com/document/d/{doc}/edit"}


def comments(body):
    doc = body.get("doc_id")
    if not doc:
        raise RuntimeError("doc_id is required")
    fields = "comments(content,deleted,resolved,author/displayName,quotedFileContent/value,replies(content,deleted)),nextPageToken"
    out, token = [], None
    while True:
        url = f"{DRIVE}/files/{doc}/comments?pageSize=100&fields={fields}" + (f"&pageToken={token}" if token else "")
        js = check(session().get(url))
        for c in js.get("comments", []):
            if c.get("deleted"):
                continue
            out.append({"content": c.get("content", ""), "quoted": (c.get("quotedFileContent") or {}).get("value", ""),
                        "author": (c.get("author") or {}).get("displayName", ""), "resolved": bool(c.get("resolved")),
                        "replies": [r.get("content", "") for r in c.get("replies", []) if not r.get("deleted")]})
        token = js.get("nextPageToken")
        if not token:
            return {"comments": out}


ACTIONS = {"create": create, "update": update, "comments": comments}


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if not web.authorized(self):
            return web.send(self, 401, {"error": "Wrong or missing team password."})
        try:
            body = web.read_json(self)
            fn = ACTIONS.get(body.get("action"))
            if not fn:
                return web.send(self, 404, {"error": "unknown action"})
            return web.send(self, 200, fn(body))
        except Exception as e:  # noqa: BLE001
            return web.send(self, 400, {"error": str(e)})
