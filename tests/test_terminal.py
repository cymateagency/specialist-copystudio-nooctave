"""The Claude Code copy terminal (scripts/terminal.py, lib/copylint.py): the checks, and that a saved copy lands in Copy
Studio's record for its campaign. No network, no Anthropic API: a throwaway SQLite database."""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.mkdtemp()
os.environ["GTM_DB_PATH"] = str(Path(TMP) / "t.db")
os.environ["GTM_DOC_DIR"] = str(Path(TMP) / "docs")
os.environ.pop("DATABASE_URL", None)
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "scripts"))
import copylint  # noqa: E402
import terminal  # noqa: E402
import store  # noqa: E402

COPY = {
    "client": "Acme Ads", "campaign": "Running Ads",
    "brief": "CLIENT: Acme Ads - AI ad generator",
    "checklist": {"pain": "ad tests capped by design time", "outcome": "about 30k a month in new revenue", "what_we_do": "AI ad generator", "case_study": ""},
    "emails": [
        {"tag": "SHORT A", "subject": "ad testing", "body": "Hey {{first_name}}, not sure if your ad tests are capped by design time.\n\nMost ideas never run.\n\nWe've helped teams add about 30k a month in new revenue with an AI ad generator. Worth a look?"},
        {"tag": "SHORT B", "subject": "ad ideas", "body": "Hey {{first_name}}, not sure if ad ideas sit waiting on design, but we've helped teams add about 30k a month with an AI ad generator.\n\nThat's more ads tested each week.\n\nWould love to get your thoughts on it, if you're open to connecting?"},
    ],
    "followups": [{"delay_days": 3, "body": "Btw, we've helped teams add about 30k a month with it. Worth a look?"}],
}


def run(*argv):
    buf = io.StringIO()
    with redirect_stdout(buf):
        terminal.OUT = buf
        try:
            terminal.main(list(argv))
        except SystemExit:
            pass
    terminal.OUT = sys.stdout
    return json.loads(buf.getvalue())


class LintTest(unittest.TestCase):
    def test_clean_copy_ships(self):
        r = copylint.lint(COPY)
        self.assertTrue(r["ok"], r["blocking"])

    def test_blocks_like_copy_studio(self):
        bad = json.loads(json.dumps(COPY))
        bad["emails"][0]["body"] = "Hey {{first_name}}, we grow revenue 30% with {{personalization}}. Free demo: https://x.co"
        r = copylint.lint(bad)
        text = " ".join(r["blocking"])
        for want in ("percentage", "{{personalization}}", "link", "spam words", "doesn't open with their pain"):
            self.assertIn(want, text)

    def test_company_name_merge_allowed_and_promise_warned(self):
        r = copylint.qa("Hey {{first_name}}, not sure if {{company_name}} misses reorders, but we'll help you add 30k a month.", "", True, "", 80)
        self.assertFalse([f for f in r["flags"] if f["level"] == "bad"])
        self.assertTrue(any("promises the reader" in f["text"] for f in r["flags"]))

    def test_one_or_two_followups_and_no_medium(self):
        bad = json.loads(json.dumps(COPY))
        bad["emails"].append({"tag": "MEDIUM", "subject": "x", "body": "x"})
        bad["followups"] = []
        text = " ".join(copylint.lint(bad)["blocking"])
        self.assertIn("no Medium", text)
        self.assertIn("1 or 2 follow ups", text)


class SaveTest(unittest.TestCase):
    def test_save_lands_in_copy_studio_record(self):
        f = Path(TMP) / "copy.json"
        f.write_text(json.dumps(COPY), encoding="utf-8")
        r = run("save", str(f), "--who", "Test")
        self.assertTrue(r["saved"], r)
        self.assertEqual(r["record"], "studios/acme-ads--running-ads")
        self.assertEqual(r["record"], "studios/" + "acme-ads"[:40] + "--" + "running-ads"[:37])
        d = store.get_doc(r["record"])["data"]
        self.assertEqual([v["tag"] for v in d["variants"]], ["SHORT A", "SHORT B"])
        self.assertEqual(d["ck"]["followups"], "1")
        self.assertEqual(d["fuN"], 1)
        self.assertEqual(d["plan"]["core"]["what_we_do"], "AI ad generator")
        self.assertEqual(store.get_doc("studios/acme-ads---index")["data"]["campaigns"], ["Running Ads"])
        self.assertIsNone(store.get_doc("clients/acme-ads"))  # save never creates a client
        r2 = run("save", str(f), "--who", "Test")
        self.assertEqual(r2["versions"], {"SHORT A": 2, "SHORT B": 2})
        s = run("show", "Acme Ads", "--campaign", "Running Ads")
        self.assertEqual(len(s["emails"]), 2)

    def test_example_fills_merge_fields(self):
        f = Path(TMP) / "ex.json"
        f.write_text(json.dumps(COPY), encoding="utf-8")
        r = run("example", str(f), "--lead", json.dumps({"first": "jeff", "company": "CredCore", "title": "Head of Growth"}))
        self.assertTrue(r["emails"]["SHORT A"]["body"].startswith("Hey Jeff,"))
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["example"]["lead"]["first"], "Jeff")

    def test_no_airtable_anywhere(self):
        import common
        calls = []
        orig = common._airtable
        common._airtable = lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("Airtable was called"))
        os.environ.pop("AIRTABLE_TOKEN", None)
        try:
            f = Path(TMP) / "na.json"
            f.write_text(json.dumps({**COPY, "client": "Solo Co", "campaign": "No Airtable"}), encoding="utf-8")
            self.assertTrue(run("save", str(f), "--who", "Test")["saved"])
            run("example", str(f), "--lead", json.dumps({"first": "Ana", "company": "X", "title": "CMO"}))
            ctx = run("context", "Solo Co", "--campaign", "No Airtable")
            self.assertEqual(ctx["saved_copy"]["campaign"], "No Airtable")
            self.assertIn("No Smartlead API key", ctx["smartlead"]["error"])  # asks for the client's key, never Airtable
            run("clients")
            run("doc", "Solo Co", "--campaign", "No Airtable", "--no-open")
        finally:
            common._airtable = orig
        self.assertEqual(calls, [])
        self.assertNotIn("AIRTABLE_TOKEN", terminal.KEYS)

    def test_never_the_anthropic_key(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-test"
        terminal.load_keys()
        self.assertNotIn("ANTHROPIC_API_KEY", os.environ)
        self.assertEqual(os.environ.get("GTM_NO_API"), "1")


if __name__ == "__main__":
    unittest.main()
