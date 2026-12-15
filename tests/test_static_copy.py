"""The engine without Octave: static copy filled per lead (lib/merge.py, lib/emailrun.run_agent, the preview tool) and
the research parsing (lib/research.py). No network: Claude is never called here."""
import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy" / "studio"))
sys.path.insert(0, str(ROOT / "stages" / "2-lead-list"))
import merge  # noqa: E402
import emailrun  # noqa: E402
import research  # noqa: E402

LEAD = {"first": "MARIA", "last": "Lopez", "title": "VP of Operations", "company": "Acme Health, Inc.", "location": "Austin, Texas, United States",
        "email": "maria@acme.com"}


class MergeTest(unittest.TestCase):
    def test_fill(self):
        out, miss = merge.render("Hey {{first_name}}, most {{title}}s at teams like {{company_name}} in {{city}}. {{sender_first_name}}", LEAD)
        self.assertEqual(out, "Hey Maria, most VP of Operationss at teams like Acme Health in Austin. {{sender_first_name}}")
        self.assertEqual(miss, [])

    def test_fallbacks_and_aliases(self):
        out, miss = merge.render("Hi {{ First Name }} at {{company}}", {"company": ""})
        self.assertEqual(out, "Hi there at your team")
        self.assertEqual(miss, ["company_name", "first_name"])

    def test_unknown_fields(self):
        self.assertEqual(merge.unknown("since {{personalization}}, {{first_name}} {{sender_first_name}}"), ["personalization"])

    def test_names_keep_their_case(self):
        self.assertEqual(merge.values({"first": "McKenzie"})["first_name"], "McKenzie")


class EmailJobTest(unittest.TestCase):
    def test_run_agent_is_a_static_fill(self):
        v = {"id": "A", "subject": "quick q for {{company_name}}", "email1": "{{first_name}}, Jo from Blooio here."}
        r = emailrun.run_agent("Blooio", v, LEAD, "", [])
        self.assertEqual(r["subject"], "quick q for Acme Health")
        self.assertEqual(r["body"], "Maria, Jo from Blooio here.")
        self.assertEqual(r["flags"], [])

    def test_bad_field_fails_the_lead_and_the_snapshot(self):
        v = {"id": "A", "subject": "hi", "email1": "since {{personalization}}"}
        self.assertIn("error", emailrun.run_agent("Blooio", v, LEAD, "", []))
        studio = {"variants": [{"id": "A", "tag": "SHORT A", "current": 0, "versions": [{"subject": "hi", "email1": "since {{personalization}}"}]}]}
        with self.assertRaises(emailrun.JobError):
            emailrun.snapshot(studio)


class PreviewToolTest(unittest.TestCase):
    def test_preview(self):
        import bridge
        out = bridge.preview_leads({"leads": [LEAD, {"first": "", "company": "Beta", "email": "x@beta.io"}],
                                    "variants": [{"tag": "SHORT A", "subject": "hey", "email1": "Hey {{first_name}} at {{company_name}}"}]})
        self.assertEqual(out["results"]["maria@acme.com"]["SHORT A"]["body"], "Hey Maria at Acme Health")
        self.assertEqual(out["results"]["x@beta.io"]["SHORT A"]["body"], "Hey there at Beta")
        self.assertTrue(out["results"]["x@beta.io"]["SHORT A"]["flags"])
        self.assertNotIn("octave_context", bridge.TOOLS)
        self.assertNotIn("start_agent_runs", bridge.TOOLS)


class ResearchTest(unittest.TestCase):
    def test_campaigns_parse(self):
        text = 'CAMPAIGN STRATEGY — X\n...\n```json\n[{"rank":1,"name":"A","filters":{"jobTitles":["COO"],"companyLocations":["Canada"],"employeeSizeMin":50}},{"rank":2,"name":"B"},{"rank":3,"name":"C"}]\n```'
        cs = research._campaigns(text)
        self.assertEqual([c["name"] for c in cs], ["A", "B", "C"])
        spec = research.lead_spec(cs[0]["filters"])
        self.assertEqual(spec["titles"]["include"], ["COO"])
        self.assertEqual(spec["person_location"]["include"], [{"continent": "North America", "country": "Canada"}])
        self.assertEqual(spec["employees"]["presets"][:2], ["21-50", "51-100"])
        self.assertIn("10001+", spec["employees"]["presets"])
        import aiark_payload
        aiark_payload.build(spec)  # the spec is one the AI Ark payload builder accepts

    def test_prompts_present(self):
        for n in ("market-research.md", "campaign-strategy.md", "research-checklist.md"):
            self.assertIn("#", research._prompt(n))
        with self.assertRaises(research.ResearchError):
            research.market("", "X")


if __name__ == "__main__":
    unittest.main()


class ClientRegistryTest(unittest.TestCase):
    """Any client: saved in the engine itself, never Airtable. The Smartlead key is write-only."""
    def test_save_and_key(self):
        import tempfile, os, importlib
        os.environ.pop("DATABASE_URL", None)
        import store, clients, common
        with tempfile.TemporaryDirectory() as d:
            old = getattr(store, "DB_PATH", None)
            if old is not None:
                store.DB_PATH = Path(d) / "t.db"
            name = "Brand New Co " + os.urandom(3).hex()
            c = clients.save(name, "https://www.BrandNew.co/about", None, "sells to dentists", "Ana")
            self.assertEqual(c["website"], "brandnew.co")
            self.assertFalse(c["has_smartlead_key"])
            with self.assertRaises(SystemExit):  # no key yet: a clear message, no Airtable lookup
                common.smartlead_key(name)
            clients.save(name, smartlead_key="sl_123")
            self.assertEqual(common.smartlead_key(name), "sl_123")
            got = clients.get(name)
            self.assertTrue(got["has_smartlead_key"])
            self.assertNotIn("smartlead_key", got)
            self.assertEqual(got["website"], "brandnew.co")   # an update without a website keeps it
            self.assertIn(name, [x["name"] for x in clients.list_()])
            import bridge
            self.assertIn(name, bridge.list_clients({})["clients"])
            if old is not None:
                store.DB_PATH = old
