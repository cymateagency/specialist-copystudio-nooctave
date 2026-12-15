"""Reading what the CSM points at: links typed in any text box, uploaded PDFs (onboarding forms), Fathom calls and
the call recaps in Airtable's Transcript Intake table.

Web pages are fetched server side with a guard against internal addresses, trimmed to text and saved in the team
database for 7 days, so the same link isn't fetched twice.
"""
import base64, hashlib, html.parser, io, ipaddress, json, os, re, socket, time, urllib.error, urllib.parse, urllib.request

import store

PAGE_TTL = 7 * 86400
MAX_BYTES = 2_500_000
PAGE_CHARS, SUB_CHARS = 9000, 3500
UA = "Mozilla/5.0 (compatible; CymateGTMTerminal/1.0; +https://cymate.io)"
FILE_EXT = {"html", "htm", "pdf", "doc", "docx", "csv", "xlsx", "png", "jpg", "jpeg", "gif", "json", "md", "py", "js", "ts",
            "txt", "zip", "mp4", "mov", "svg", "css", "xml", "eg", "ie", "etc"}
SUBPAGE = re.compile(r"/(about|company|pricing|plans|product|products|platform|solutions?|customers|case-stud|why|features)", re.I)
URL_RE = re.compile(r"(?<![@\w.-])((?:https?://)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24})(?::\d{2,5})?(?:/[^\s<>\"'()\]]*)?)", re.I)


class ReadError(Exception):
    pass


# ---------- links ----------

def find_links(text, limit=8):
    """URLs and bare domains (xya.com) in free text, normalized to https URLs, in order, no duplicates."""
    out = []
    for m in URL_RE.finditer(text or ""):
        raw, tld = m.group(1).rstrip(".,;:!?"), m.group(2).lower()
        if tld in FILE_EXT and not raw.lower().startswith("http"):
            continue
        url = raw if re.match(r"https?://", raw, re.I) else "https://" + raw
        if url.lower() not in (u.lower() for u in out):
            out.append(url)
        if len(out) >= limit:
            break
    return out


def _check_host(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ReadError("only http and https links can be read")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ReadError("that site doesn't exist (no DNS)")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise ReadError("internal addresses can't be read")


class _Guard(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_Guard)


def _get(url, timeout=12):
    _check_host(url)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/pdf;q=0.9,*/*;q=0.5"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.geturl(), (r.headers.get("Content-Type") or "").lower(), r.read(MAX_BYTES)
    except urllib.error.HTTPError as e:
        raise ReadError(f"the site answered {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ReadError(f"couldn't open it ({getattr(e, 'reason', e)})")


class _Text(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self.title, self.desc, self._skip, self._in_title = [], [], "", "", 0, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and (a.get("name") or a.get("property") or "").lower() in ("description", "og:description") and not self.desc:
            self.desc = a.get("content") or ""
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if tag in self.SKIP:
            self._skip += 1
        if tag in ("p", "div", "li", "h1", "h2", "h3", "h4", "br", "tr", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def _html_text(raw):
    p = _Text()
    try:
        p.feed(raw.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - broken HTML still gives what was parsed
        pass
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return p.title.strip(), p.desc.strip(), text, p.links


def read_page(url, fresh=False):
    """{url, title, text, error?}: one page and, for a site's homepage, up to 2 of its about/pricing/product pages."""
    key = "web/" + hashlib.sha1(url.lower().encode()).hexdigest()
    if not fresh:
        hit = store.get_doc(key)
        if hit and time.time() - (hit.get("updated_at") or 0) < PAGE_TTL:
            return {**hit["data"], "cached": True}
    try:
        if GDOC.search(url):
            out = read_gdoc(url)
            store.set_doc(key, out, "reader")
            return out
        final, ctype, raw = _get(url)
        if "pdf" in ctype or final.lower().endswith(".pdf"):
            out = {"url": url, "title": final.rsplit("/", 1)[-1], "text": pdf_text(raw)[:PAGE_CHARS * 2]}
        else:
            title, desc, text, links = _html_text(raw)
            out = {"url": url, "title": title, "text": ((desc + "\n") if desc else "") + text[:PAGE_CHARS]}
            path = urllib.parse.urlparse(final).path
            if path in ("", "/"):
                host = urllib.parse.urlparse(final).hostname
                subs = []
                for href in links:
                    u = urllib.parse.urljoin(final, href).split("#")[0]
                    if urllib.parse.urlparse(u).hostname == host and SUBPAGE.search(urllib.parse.urlparse(u).path) and u not in subs:
                        subs.append(u)
                out["pages"] = []
                for u in subs[:2]:
                    try:
                        _, _, r2 = _get(u, timeout=8)
                        t2, _, x2, _ = _html_text(r2)
                        out["pages"].append({"url": u, "title": t2, "text": x2[:SUB_CHARS]})
                    except ReadError:
                        continue
        if len(out["text"]) < 200 and not out.get("pages"):
            out["note"] = "The page has almost no text without JavaScript, so only the title and description were read."
    except ReadError as e:
        return {"url": url, "error": str(e)}
    store.set_doc(key, out, "reader")
    return out


def read_links(text=None, urls=None, fresh=False):
    urls = urls or find_links(text or "")
    return {"pages": [read_page(u, fresh) for u in urls[:8]]}


def pages_block(pages):
    """The pages as one block of prompt text."""
    out = []
    for p in pages:
        if p.get("error"):
            out.append(f"=== {p['url']}: could not be read ({p['error']})")
            continue
        out.append(f"=== {p['url']} | {p.get('title') or ''}\n{p.get('text') or ''}")
        for s in p.get("pages") or []:
            out.append(f"--- {s['url']} | {s.get('title') or ''}\n{s.get('text') or ''}")
    return "\n".join(out)


# ---------- PDFs ----------

def pdf_text(data):
    from pypdf import PdfReader
    try:
        r = PdfReader(io.BytesIO(data))
        text = "\n".join((pg.extract_text() or "") for pg in r.pages[:60])
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"that PDF couldn't be read ({type(e).__name__})")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def docx_text(data):
    """Word (.docx): paragraphs and table cells from word/document.xml, no extra library."""
    import zipfile
    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        raise ReadError(f"that Word file couldn't be read ({type(e).__name__})")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"</w:tc>", " | ", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def read_file(name, data_b64):
    """An uploaded onboarding form or matrix: PDF, Word (.docx) or plain text."""
    try:
        data = base64.b64decode(data_b64.split(",", 1)[-1])
    except Exception:  # noqa: BLE001
        raise ReadError("the file didn't upload correctly")
    if data.startswith(b"%PDF"):
        text, kind = pdf_text(data), "PDF"
    elif data.startswith(b"PK") and name.lower().endswith(".docx"):
        text, kind = docx_text(data), "Word file"
    elif name.lower().endswith((".txt", ".md", ".csv")):
        text, kind = data.decode("utf-8", "replace").strip(), "text file"
    else:
        raise ReadError("upload a PDF, a Word file (.docx) or a text file. For a Google Doc: File > Download > PDF, or paste its link")
    out = {"name": name, "chars": len(text), "text": text[:60000]}
    if len(text) < 100:
        out["note"] = f"Almost no text came out: the {kind} may be a scan (an image). Paste its content into the notes instead."
    return out


read_pdf = read_file


# ---------- Google Docs links ----------

GDOC = re.compile(r"docs\.google\.com/(document|spreadsheets|presentation)/d/([A-Za-z0-9_-]{20,})")
EXPORT = {"document": ("txt", "text/plain"), "spreadsheets": ("csv", "text/csv"), "presentation": ("txt", "text/plain")}


def read_gdoc(url):
    """A Google Doc, Sheet or Slides link: through the service account when it can see the file, else the public
    export (works when the file is shared as 'anyone with the link')."""
    m = GDOC.search(url)
    kind, fid = m.group(1), m.group(2)
    fmt, mime = EXPORT[kind]
    if os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
        try:
            from google.oauth2 import service_account
            from google.auth.transport.requests import AuthorizedSession
            creds = service_account.Credentials.from_service_account_info(json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
                                                                          scopes=["https://www.googleapis.com/auth/drive.readonly"])
            s = AuthorizedSession(creds)
            meta = s.get(f"https://www.googleapis.com/drive/v3/files/{fid}", params={"fields": "name", "supportsAllDrives": "true"})
            r = s.get(f"https://www.googleapis.com/drive/v3/files/{fid}/export", params={"mimeType": mime})
            if r.status_code == 200:
                return {"url": url, "title": (meta.json().get("name") if meta.ok else "") or "Google file", "text": r.text[:60000]}
        except Exception:  # noqa: BLE001 - fall back to the public export
            pass
    try:
        req = urllib.request.Request(f"https://docs.google.com/{kind}/d/{fid}/export?format={fmt}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            raw = r.read(MAX_BYTES)
        if "html" in ctype:  # Google answered with its sign-in page: the file is private
            raise ReadError("private")
        text = raw.decode("utf-8", "replace").lstrip("﻿")
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "Google file")
        return {"url": url, "title": first[:80], "text": text[:60000]}
    except (ReadError, urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError):
        raise ReadError("that Google file is private. Share it as 'anyone with the link can view', or download it as PDF and drop it here")


# ---------- Fathom ----------

FATHOM = "https://api.fathom.ai/external/v1"


def _env(name):
    """An env var, or on Windows the user's saved one (setx), like AIRTABLE_TOKEN in lib/common.py."""
    v = os.environ.get(name)
    if not v and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                v = winreg.QueryValueEx(k, name)[0]
        except OSError:
            v = None
    return v


def _fathom(path, params=None):
    key = _env("FATHOM_API_KEY")
    if not key:
        raise ReadError("Fathom isn't connected on this server (FATHOM_API_KEY isn't set). Paste the call notes instead.")
    q = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    req = urllib.request.Request(FATHOM + path + q, headers={"X-Api-Key": key, "Accept": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise ReadError(f"Fathom answered {e.code}" + (": check FATHOM_API_KEY" if e.code in (401, 403) else ""))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ReadError(f"Fathom didn't answer ({getattr(e, 'reason', e)})")


OWN_DOMAINS = {"cymate.io", "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com", "me.com"}


def _call(m):
    return {"id": str(m.get("recording_id") or m.get("id")), "title": m.get("title") or m.get("meeting_title") or "",
            "date": (m.get("created_at") or m.get("scheduled_start_time") or "")[:10], "url": m.get("share_url") or m.get("url") or ""}


def _domains(m):
    out = set()
    for i in m.get("calendar_invitees") or []:
        d = (i.get("email_domain") or (i.get("email") or "").rpartition("@")[2]).lower()
        if d and d not in OWN_DOMAINS:
            out.add(d)
    return out


def _pages(params, pages):
    cursor = None
    for _ in range(pages):
        js = _fathom("/meetings", {**params, **({"cursor": cursor} if cursor else {})})
        yield from js.get("items") or []
        cursor = js.get("next_cursor")
        if not cursor:
            return


def fathom_calls(client, scan=8, per_domain=20):
    """The client's recorded calls, newest first. The client's email domains come from recent calls whose title
    names the client (or a guess like blooio.com); then every call with someone from those domains is listed."""
    name = client.strip().lower()
    key = re.sub(r"[^a-z0-9]", "", name)
    found, domains = {}, set()
    for m in _pages({}, scan):
        title = (m.get("title") or m.get("meeting_title") or "").lower()
        doms = _domains(m)
        if name and (name in title or any(key and key in d.replace("-", "").replace(".", "") for d in doms)):
            found[str(m.get("recording_id"))] = _call(m)
            domains |= {d for d in doms if key and key[:5] in d.replace("-", "")} or doms
    if not domains and key:
        domains = {key + ".com"}
    for d in sorted(domains)[:3]:
        for m in _pages({"calendar_invitees_domains[]": d}, per_domain):
            found.setdefault(str(m.get("recording_id")), _call(m))
    return sorted(found.values(), key=lambda c: c["date"], reverse=True)


def fathom_transcript(recording_id):
    js = _fathom(f"/recordings/{urllib.parse.quote(str(recording_id))}/transcript")
    lines = []
    for t in js.get("transcript") or []:
        who = (t.get("speaker") or {}).get("display_name") or "Speaker"
        lines.append(f"{who}: {t.get('text', '')}")
    return "\n".join(lines)


# ---------- Airtable call recaps ----------

RECAP_TABLE = "tblagqZTMi5KpvEVm"


def recaps(client, n=8):
    """The call recaps in Transcript Intake linked to this client, newest first."""
    import common
    name = client.strip().replace("'", "\\'").lower()
    params = {"pageSize": n, "sort[0][field]": "Meeting Date", "sort[0][direction]": "desc",
              "filterByFormula": f"FIND('{name}', LOWER(ARRAYJOIN({{Client}}, ',')))",
              "fields[]": ["Meeting Title", "Meeting Date", "Transcript"]}
    try:
        js = common._airtable(f"{common.CONFIG['airtable']['base']}/{RECAP_TABLE}", params)
    except SystemExit as e:
        raise ReadError(str(e))
    out = []
    for r in js.get("records") or []:
        f = r.get("fields") or {}
        out.append({"id": r["id"], "title": f.get("Meeting Title") or "Call recap", "date": f.get("Meeting Date") or "",
                    "text": str(f.get("Transcript") or "")[:20000]})
    return out
