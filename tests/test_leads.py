"""Lead search: payloads, caching, review flow and pull, against a fake AI Ark (no network, no credits).
Run: python -m unittest discover tests"""
import os, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
os.environ.pop("DATABASE_URL", None)
os.environ.pop("SLACK_WEBHOOK_URL", None)
import store  # noqa: E402
import leads  # noqa: E402

SPEC = {"titles": {"include": ["COO", "VP Operations"]},
        "person_location": {"include": [{"country": "United States"}]},
        "employees": {"presets": ["51-100", "101-200"]}}


def person(i, domain=None):
    return {"id": f"p{i}", "profile": {"first_name": f"F{i}", "last_name": "L", "title": "COO"},
            "link": {"linkedin": f"https://linkedin.com/in/p{i}"},
            "company": {"summary": {"name": f"Co{i}"}, "link": {"domain": domain or f"co{i}.com"}}}


class FakeArk:
    def __init__(self, n=250, no_email=()):
        self.people = [person(i) for i in range(n)]
        self.no_email = set(no_email)
        self.searches = self.exports = 0

    def __call__(self, method, url, body):
        if url.endswith("/people"):
            self.searches += 1
            s, pg = body["size"], body["page"]
            return 200, {"totalElements": len(self.people), "content": self.people[pg * s:(pg + 1) * s]}
        if url.endswith("/people/export/single"):
            self.exports += 1
            pid = body["id"]
            out = [] if pid in self.no_email else [{"address": f"{pid}@x.com", "status": "VALID"}]
            return 200, {"email": {"output": out}}
        return 404, {}


class LeadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")
        self.ark = leads.HTTP = FakeArk()

    def tearDown(self):
        store.reset()
        self.tmp.cleanup()

    def submit(self, **k):
        return leads.submit({"client": "Acme", "campaign": "C1", "who": "Ana", "n": 5, "spec": SPEC, **k})["search"]

    def test_preview_shows_both_payloads_and_filters(self):
        r = leads.preview({"spec": SPEC, "client": "Acme"})
        self.assertEqual(r["total"], 250)
        self.assertEqual(r["inapp"]["include_latest_title"], ["COO", "VP Operations"])
        self.assertIn("contact", r["api_body"])
        self.assertNotIn("page", r["api_body"])
        names = [f["filter"] for f in r["filters"]]
        self.assertIn("Job title (current) · include", names)
        self.assertIn("Company headcount", names)
        self.assertFalse(r["from_cache"])
        self.assertTrue(leads.preview({"spec": SPEC})["from_cache"])
        self.assertEqual(self.ark.searches, 1)
        # AI Ark charges 0.5 credit per person returned: the preview asks for 10, not a page of 100
        self.assertEqual(r["page_size"], 10)
        self.assertEqual(len(r["sample"]), 8)

    def test_api_payload_from_ai_ark_replaces_body(self):
        pasted = 'POST https://api\n{"account": {"industries": {"any": {"include": ["Logistics"]}}}, "page": 3, "size": 9}'
        r = leads.preview({"spec": SPEC, "api_payload": pasted})
        self.assertEqual(r["source"], "ai_ark")
        self.assertEqual(r["api_body"], {"account": {"industries": {"any": {"include": ["Logistics"]}}}})

    def test_review_flow(self):
        s = self.submit()
        self.assertEqual(s["status"], "pending")
        with self.assertRaises(leads.LeadError):
            leads.pull({"id": s["id"]})
        with self.assertRaises(leads.LeadError):
            leads.review({"id": s["id"], "decision": "send_back", "who": "Jairo"})  # needs a note
        s = leads.review({"id": s["id"], "decision": "send_back", "who": "Jairo", "note": "Drop VP"})["search"]
        self.assertEqual(s["status"], "changes")
        s = self.submit(id=s["id"], spec={**SPEC, "titles": {"include": ["COO"]}})
        self.assertEqual(s["status"], "pending")
        self.assertEqual([e["what"] for e in s["events"]], ["submitted", "sent back", "resubmitted"])
        s = leads.review({"id": s["id"], "decision": "approve", "who": "Jairo"})["search"]
        self.assertEqual(s["status"], "approved")
        with self.assertRaises(leads.LeadError):
            leads.review({"id": s["id"], "decision": "approve", "who": "Jairo"})

    def test_edit_and_approve_keeps_before(self):
        s = self.submit()
        s = leads.review({"id": s["id"], "decision": "edit", "who": "Jairo", "spec": {**SPEC, "titles": {"include": ["COO"]}}})["search"]
        self.assertEqual(s["status"], "approved")
        self.assertEqual(s["inapp"]["include_latest_title"], ["COO"])
        self.assertIn("before", s["events"][-1])

    def test_pull_pays_once_and_skips_used(self):
        self.ark.no_email = {"p1"}
        s = self.submit()
        leads.review({"id": s["id"], "decision": "approve", "who": "Jairo"})
        r = leads.pull({"id": s["id"], "who": "Ana"})
        self.assertEqual(len(r["leads"]), 5)
        self.assertNotIn("p1", [p["aiark_id"] for p in r["leads"]])
        self.assertEqual(r["aiark_credits"], 6)
        self.assertEqual(r["search"]["status"], "pulled")

        # same client, new campaign: the 5 already given are skipped; p1 (no email) is not paid for again
        s2 = self.submit(campaign="C2")
        leads.review({"id": s2["id"], "decision": "approve", "who": "Jairo"})
        r2 = leads.pull({"id": s2["id"]})
        self.assertEqual(r2["skipped_already_used"], 5)
        self.assertEqual(r2["aiark_credits"], 5)
        self.assertFalse({p["aiark_id"] for p in r["leads"]} & {p["aiark_id"] for p in r2["leads"]})

        # another client, same search: everything comes from the database, no credits
        s3 = leads.submit({"client": "Other", "who": "Bo", "n": 5, "spec": SPEC})["search"]
        leads.review({"id": s3["id"], "decision": "approve", "who": "Jairo"})
        r3 = leads.pull({"id": s3["id"]})
        self.assertEqual((r3["reused"], r3["aiark_credits"]), (5, 0))

    def test_pull_goes_to_next_page(self):
        s = leads.submit({"client": "Acme", "who": "Ana", "n": 120, "spec": SPEC})["search"]
        leads.review({"id": s["id"], "decision": "approve", "who": "Jairo"})
        r = leads.pull({"id": s["id"]})
        self.assertEqual(len(r["leads"]), 120)
        self.assertEqual(r["aiark_credits"], 120)

    def test_pulled_search_returns_its_leads(self):
        s = self.submit()
        leads.review({"id": s["id"], "decision": "approve", "who": "Jairo"})
        r = leads.pull({"id": s["id"]})
        g = leads.get({"id": s["id"]})
        self.assertEqual([p["email"] for p in g["leads"]], [p["email"] for p in r["leads"]])
        self.assertNotIn("leads", leads.get({"id": self.submit(campaign="C9")["id"]}))

    def test_docs_round_trip(self):
        self.assertIsNone(store.get_doc("studios/acme"))
        store.set_doc("studios/acme", {"client": "Acme", "variants": []}, "Ana")
        store.set_doc("studios/acme", {"client": "Acme", "variants": [1]}, "Bo")
        d = store.get_doc("studios/acme")
        self.assertEqual((d["data"]["variants"], d["updated_by"]), ([1], "Bo"))

    def test_studio_per_campaign(self):
        store.set_doc("studios/eleven-agency", {"variants": ["old"]}, "Ana")  # copy from before campaigns had names
        store.set_doc("studios/eleven-agency--cannabis-brands", {"variants": ["cannabis"]}, "Ana")
        self.assertEqual(store.studio_doc("Eleven Agency", "Cannabis Brands")["data"]["variants"], ["cannabis"])
        self.assertEqual(store.studio_doc("Eleven Agency", "", "Cannabis brands")["data"]["variants"], ["cannabis"])
        self.assertEqual(store.studio_doc("Eleven Agency", "Pet stores")["data"]["variants"], ["old"])  # no copy yet: the untitled one
        store.set_doc("sessions/ss-1", {"search_id": "s_1", "campaign": "Cannabis brands"}, "Ana")
        self.assertEqual(store.campaign_of_search("s_1"), "Cannabis brands")

    def test_validation(self):
        with self.assertRaises(leads.LeadError):
            leads.submit({"client": "Acme", "who": "Ana", "n": 0, "spec": SPEC})
        with self.assertRaises(leads.LeadError):
            leads.submit({"client": "", "who": "Ana", "n": 5, "spec": SPEC})
        self.assertEqual(len(leads.list_({"client": "acme"})["searches"]), 0)


if __name__ == "__main__":
    unittest.main()
