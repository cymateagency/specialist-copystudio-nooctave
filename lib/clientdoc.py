"""The client copy doc, in the same layout as the Cymate Engine without Octave's "Copy for a Google Doc" (docHtml in its
copy.html): the campaign, the pain and outcome, "Initial Email" with the subject lines, each variant as one real prospect
gets it, then the follow ups. Built as blocks, written out as HTML (for a Google Doc) or as a .docx (no extra library:
a .docx is a zip of a few XML files). Google Drive opens the .docx as a formatted Google Doc."""
import html, io, json, re, time, zipfile

WORDS = ["One", "Two", "Three"]


def _cap(t):
    t = str(t or "").strip()
    return t[:1].upper() + t[1:]


def blocks(client, campaign, checklist, emails, followups, example=None):
    """[(kind, text)] with kind in h1, h2, h3, p, i (italic paragraph), b (bold paragraph), li."""
    ck = checklist or {}
    short = re.sub(r"[.,]?\s*(inc|llc|ltd|corp|co)\.?$", "", client or "", flags=re.I).strip()
    out = [("h2", campaign or f"{short} cold email campaign")]
    if ck.get("pain"):
        out += [("b", "The pain we lead with"), ("li", _cap(ck["pain"]))]
    if ck.get("outcome"):
        out += [("b", "Desired outcome"), ("li", _cap(ck["outcome"]) + (f" ({ck['case_study']})" if ck.get("case_study") else ""))]
    subs = []
    for e in emails:
        for s in [e.get("subject")] + list(e.get("subject_alts") or []):
            if s and s not in subs:
                subs.append(s)
    out += [("h1", "Initial Email"), ("b", "Subject lines:")] + [("li", s) for s in subs[:6]]
    ex = example or {}
    lead = ex.get("lead") or {}
    filled = ex.get("emails") or {}
    who = " ".join(x for x in (lead.get("first"), lead.get("last")) if x)
    who += (f", {lead['title']}" if lead.get("title") else "") + (f" at {lead['company']}" if lead.get("company") else "")
    for k, e in enumerate(emails):
        f = filled.get(e.get("tag")) or {}
        out.append(("h3", f"Variant {WORDS[k] if k < len(WORDS) else k + 1}" + (f" - Example #1 ({lead.get('company')})" if f and lead.get("company") else "")))
        if f.get("body"):
            out.append(("i", f"As {who} gets it. Every lead gets the same words with their name filled in."))
            body = f["body"]
        else:
            out.append(("i", "The template (no real lead example yet)."))
            body = e.get("body") or ""
        out += [("p", p) for p in _paras(body)] + [("p", "%signature%")]
    for i, fu in enumerate(followups or []):
        b = fu.get("body") or ""
        if not re.match(r"^\s*(hey|hi|hello)\b", b, re.I):
            b = "Hi {{first_name}},\n\n" + b
        if lead.get("first"):
            b = re.sub(r"\{\{\s*first_name\s*\}\}", lead["first"], b)
        out.append(("h1", f"Follow Up #{i + 1}"))
        out += [("p", p) for p in _paras(b)] + [("p", "%signature%")]
    return out


def _paras(body):
    b = re.sub(r"\n*\s*\{\{sender_first_name\}\}\s*$", "", str(body or "")).strip()
    return [p.strip() for p in re.split(r"\n\s*\n", b) if p.strip()]


def to_html(bl):
    tag = {"h1": "h1", "h2": "h2", "h3": "h3"}
    out, in_list = [], False
    for kind, text in bl:
        t = html.escape(text).replace("\n", "<br>")
        if kind == "li":
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{t}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        out.append(f"<{tag[kind]}>{t}</{tag[kind]}>" if kind in tag else f"<p><i>{t}</i></p>" if kind == "i"
                   else f"<p><b>{t}</b></p>" if kind == "b" else f"<p>{t}</p>")
    if in_list:
        out.append("</ul>")
    return "<html><body>" + "".join(out) + "</body></html>"


# ---------- .docx ----------

STYLE = {"h1": (32, True, False, 240), "h2": (28, True, False, 200), "h3": (24, True, False, 160),
         "b": (22, True, False, 80), "i": (22, False, True, 60), "p": (22, False, False, 120), "li": (22, False, False, 40)}


def _run(text, size, bold, italic):
    props = f'<w:rFonts w:ascii="Arial" w:hAnsi="Arial"/>{"<w:b/>" if bold else ""}{"<w:i/>" if italic else ""}<w:sz w:val="{size}"/>'
    parts = str(text).split("\n")
    body = '<w:br/>'.join(f'<w:t xml:space="preserve">{html.escape(p, quote=False)}</w:t>' for p in parts)
    return f"<w:r><w:rPr>{props}</w:rPr>{body}</w:r>"


def to_docx(bl):
    paras = []
    for kind, text in bl:
        size, bold, italic, after = STYLE[kind]
        ppr = f'<w:spacing w:after="{after}"/>' + ('<w:ind w:left="360" w:hanging="240"/>' if kind == "li" else "")
        paras.append(f"<w:p><w:pPr>{ppr}</w:pPr>{_run(('• ' if kind == 'li' else '') + text, size, bold, italic)}</w:p>")
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(paras) + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
           "</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


def title(client, draft=1):
    return f"Copy_{client}_Draft#{draft}_{time.strftime('%b')}{int(time.strftime('%d'))}"


# ---------- Markdown, and the page the terminal opens ----------

def to_markdown(bl):
    out = []
    for kind, text in bl:
        if kind in ("h1", "h2", "h3"):
            out.append({"h1": "# ", "h2": "## ", "h3": "### "}[kind] + text)
        elif kind == "li":
            out.append("- " + text)
        elif kind == "b":
            out.append(f"**{text}**")
        elif kind == "i":
            out.append(f"*{text}*")
        else:
            out.append(text)
    md = []
    for i, line in enumerate(out):  # list items stay together; everything else is its own paragraph
        md.append(line)
        nxt = out[i + 1] if i + 1 < len(out) else ""
        if not (line.startswith("- ") and nxt.startswith("- ")):
            md.append("")
    return "\n".join(md).strip() + "\n"


def to_page(bl, name):
    """A page the terminal opens in the browser: the formatted copy, with Copy as Markdown and Copy formatted."""
    body = to_html(bl)[len("<html><body>"):-len("</body></html>")]
    md = json.dumps(to_markdown(bl))
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(name)}</title>
<style>
body{{font-family:Arial,sans-serif;max-width:760px;margin:0 auto;padding:0 24px 60px;color:#1f2328;line-height:1.5}}
.bar{{position:sticky;top:0;background:#fff;padding:14px 0;border-bottom:1px solid #ddd;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
button{{font:600 14px Arial;padding:9px 16px;border-radius:8px;border:1px solid #1f6feb;background:#1f6feb;color:#fff;cursor:pointer}}
button.ghost{{background:#fff;color:#1f6feb}} #msg{{color:#1a7f37;font-size:14px}}
h1{{font-size:22px;margin-top:28px}} h2{{font-size:20px}} h3{{font-size:17px;margin-top:22px}}
</style></head><body>
<div class="bar"><b>{html.escape(name)}</b>
<button id="md">Copy as Markdown</button><button class="ghost" id="rich">Copy formatted (paste into Google Docs)</button><span id="msg"></span></div>
<div id="doc">{body}</div>
<script>
const MD = {md};
const say = t => {{ const m = document.getElementById("msg"); m.textContent = t; setTimeout(() => m.textContent = "", 4000); }};
function fallbackText(t) {{ const a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); document.execCommand("copy"); a.remove(); }}
document.getElementById("md").onclick = async () => {{
  try {{ await navigator.clipboard.writeText(MD); }} catch (e) {{ fallbackText(MD); }}
  say("Copied as Markdown. In Google Docs: right click > Paste from Markdown (or turn on Tools > Preferences > Enable Markdown).");
}};
document.getElementById("rich").onclick = async () => {{
  const el = document.getElementById("doc");
  try {{ await navigator.clipboard.write([new ClipboardItem({{"text/html": new Blob([el.innerHTML], {{type: "text/html"}}), "text/plain": new Blob([el.innerText], {{type: "text/plain"}})}})]); }}
  catch (e) {{ const r = document.createRange(); r.selectNodeContents(el); const s = getSelection(); s.removeAllRanges(); s.addRange(r); document.execCommand("copy"); s.removeAllRanges(); }}
  say("Copied with formatting. Paste it into a Google Doc.");
}};
</script></body></html>"""
