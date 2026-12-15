"""Reading links, PDFs and client sources (lib/reader.py, api/read.py), with no network."""
import base64, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "api"))
import store  # noqa: E402
import reader  # noqa: E402


def tiny_pdf(lines):
    content = "BT /F1 12 Tf 50 750 Td 16 TL " + " ".join(f"({l}) Tj T*" for l in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF".encode()


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        store.reset()
        self.tmp.cleanup()

    def test_find_links(self):
        got = reader.find_links("revisa este competidor xya.com y https://www.linq.com/pricing?x=1. "
                                "mail juan@cymate.io, file copy.html, e.g. this, xya.com again")
        self.assertEqual(got, ["https://xya.com", "https://www.linq.com/pricing?x=1"])

    def test_guard_blocks_internal(self):
        for u in ("http://127.0.0.1:3000", "http://localhost/admin", "http://169.254.169.254/latest", "ftp://x.com"):
            self.assertIn("error", reader.read_page(u), u)

    def test_page_text_and_cache(self):
        html = (b"<html><head><title>Xya | Messaging</title><meta name='description' content='Business texting.'>"
                b"<script>var secret=1</script></head><body><h1>Text your customers</h1><p>Used by 500 brands.</p>"
                b"<a href='/pricing'>Pricing</a><a href='https://other.com/about'>x</a></body></html>")
        calls = []

        def fake_get(url, timeout=12):
            calls.append(url)
            return url, "text/html", html if url.endswith("xya.com") else b"<title>Pricing</title><p>$99 a month</p>"
        with mock.patch.object(reader, "_get", fake_get):
            p = reader.read_page("https://xya.com")
            again = reader.read_page("https://xya.com")
        self.assertEqual(p["title"], "Xya | Messaging")
        self.assertIn("Business texting.", p["text"])
        self.assertIn("Used by 500 brands.", p["text"])
        self.assertNotIn("secret", p["text"])
        self.assertEqual([s["url"] for s in p["pages"]], ["https://xya.com/pricing"])
        self.assertTrue(again["cached"])
        self.assertEqual(calls, ["https://xya.com", "https://xya.com/pricing"])
        block = reader.pages_block([p, {"url": "https://bad.com", "error": "the site answered 404"}])
        self.assertIn("$99 a month", block)
        self.assertIn("could not be read", block)

    def test_pdf(self):
        data = base64.b64encode(tiny_pdf(["What the company does: iMessage API", "Common objections: we use SMS"])).decode()
        out = reader.read_pdf("form.pdf", "data:application/pdf;base64," + data)
        self.assertIn("iMessage API", out["text"])
        self.assertIn("we use SMS", out["text"])
        with self.assertRaises(reader.ReadError):
            reader.read_pdf("x.pdf", base64.b64encode(b"hello").decode())

    def test_docx_and_gdoc_links(self):
        import io, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>G1 Banks &amp; lenders</w:t></w:r></w:p>"
                                            "<w:p><w:r><w:t>Offer A: fraud checks in a day</w:t></w:r></w:p></w:body></w:document>")
        out = reader.read_file("matrix.docx", base64.b64encode(buf.getvalue()).decode())
        self.assertIn("G1 Banks & lenders", out["text"])
        self.assertIn("Offer A", out["text"])
        with self.assertRaises(reader.ReadError):
            reader.read_file("x.exe", base64.b64encode(b"MZ...").decode())
        self.assertTrue(reader.GDOC.search("https://docs.google.com/document/d/14l7BiWfFGtvLyzcfeqHKVDyZxCnhQCB-Msu06DJYDlU/edit"))
        with mock.patch.object(reader, "read_gdoc", return_value={"url": "u", "title": "Matrix", "text": "G1"}) as g:
            p = reader.read_page("https://docs.google.com/document/d/14l7BiWfFGtvLyzcfeqHKVDyZxCnhQCB-Msu06DJYDlU/edit")
        self.assertEqual(p["title"], "Matrix"); g.assert_called_once()

    def test_fathom_needs_key(self):
        with mock.patch.object(reader, "_env", return_value=None):
            with self.assertRaises(reader.ReadError) as e:
                reader.fathom_calls("Blooio")
        self.assertIn("FATHOM_API_KEY", str(e.exception))

    def test_fathom_calls_and_transcript(self):
        blooio = [{"email": "aria@blooio.com"}, {"email": "juan@cymate.io"}]
        recent = {"items": [{"title": "Blooio<>Cymate Weekly Call", "recording_id": 7, "created_at": "2026-11-16T15:00:00Z", "share_url": "https://fathom.video/share/a", "calendar_invitees": blooio},
                            {"title": "Other client", "recording_id": 8, "created_at": "2026-11-15", "calendar_invitees": [{"email": "x@other.com"}]}], "next_cursor": None}
        by_domain = {"blooio.com": {"items": [recent["items"][0],  # the kickoff has no client name in its title
                                              {"title": "Aria Afshar and Jairo Liberato", "recording_id": 3, "created_at": "2026-04-23", "calendar_invitees": blooio}], "next_cursor": None}}

        def fake(path, params=None):
            if path == "/meetings":
                d = (params or {}).get("calendar_invitees_domains[]")
                return by_domain.get(d, {"items": []}) if d else recent
            return {"transcript": [{"speaker": {"display_name": "Aria"}, "text": "We sell iMessage."}]}
        with mock.patch.object(reader, "_fathom", fake):
            calls = reader.fathom_calls("Blooio")
            t = reader.fathom_transcript("3")
        self.assertEqual([c["id"] for c in calls], ["7", "3"])
        self.assertEqual(calls[0]["date"], "2026-11-16")
        self.assertEqual(t, "Aria: We sell iMessage.")

    def test_docs_allow_context(self):
        import docs
        self.assertTrue(docs.PATH.match("context/blooio"))
        self.assertTrue(docs.PATH.match("studios/blooio"))
        self.assertFalse(docs.PATH.match("web/abc"))


if __name__ == "__main__":
    unittest.main()
