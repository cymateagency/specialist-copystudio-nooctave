"""Sessions: the five starting options and each step's state read from the work itself."""
import sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
import store  # noqa: E402
import sessions  # noqa: E402


class SessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        store.reset()
        self.tmp.cleanup()

    def test_journeys_and_steps(self):
        self.assertEqual(set(sessions.JOURNEYS), {"onboarding", "campaign", "leads", "copy", "setup"})
        with self.assertRaises(sessions.SessionError):
            sessions.create({"client": "Blooio", "journey": "nope", "who": "Juan"})
        s = sessions.create({"client": "Blooio", "journey": "onboarding", "who": "Juan", "campaign": "QSR"})["session"]
        # target companies is part of the lead list step now, not a step of its own
        self.assertEqual([x["key"] for x in s["steps"]], ["context", "leads", "copy", "setup"])
        self.assertEqual(s["next"]["key"], "context")
        self.assertEqual(s["done"], 0)
        store.set_doc("context/blooio", {"status": "approved", "context_md": "x"}, "Juan")
        s = sessions.get({"id": s["id"]})["session"]
        self.assertEqual(s["steps"][0]["state"], "done")
        self.assertEqual(s["next"]["key"], "leads")
        self.assertEqual(s["next"]["url"], "/leads.html#new")
        self.assertEqual(s["steps"][1]["label"], "Describe the campaign, then build the search")
        srch = store.save_search({"client": "Blooio", "status": "pending", "events": []})
        s = sessions.update({"id": s["id"], "search_id": srch["id"], "who": "Juan"})["session"]
        self.assertEqual(s["steps"][1]["state"], "waiting")
        store.save_search({**srch, "status": "approved"})
        s = sessions.get({"id": s["id"]})["session"]
        self.assertIn("build.html", s["steps"][1]["url"])
        c = sessions.create({"client": "Clear-Tech", "journey": "copy", "who": "Ana"})["session"]
        self.assertEqual([x["key"] for x in c["steps"]], ["copy"])
        self.assertEqual({x["client"] for x in sessions.list_({})["sessions"]}, {"Blooio", "Clear-Tech"})
        # deleting a session removes only the session: the search and the context stay
        with self.assertRaises(sessions.SessionError):
            sessions.delete({"id": s["id"]})  # no name
        sessions.delete({"id": s["id"], "who": "Juan"})
        self.assertEqual({x["client"] for x in sessions.list_({})["sessions"]}, {"Clear-Tech"})
        with self.assertRaises(sessions.SessionError):
            sessions.get({"id": s["id"]})
        self.assertTrue(store.get_search(srch["id"]))
        self.assertTrue(store.get_doc("context/blooio"))

    def test_picked_tasks(self):
        """Home lets the CSM tick any tasks: the session runs only those, in order."""
        s = sessions.create({"client": "Blooio", "tasks": ["setup", "pmf"], "who": "Juan"})["session"]
        self.assertEqual([x["key"] for x in s["steps"]], ["pmf", "setup"])
        self.assertEqual(s["journey_name"], "PMF matrix + Smartlead setup")
        s = sessions.create({"client": "Blooio", "tasks": ["context", "pmf", "leads"], "who": "Juan"})["session"]
        self.assertEqual([x["key"] for x in s["steps"]], ["context", "pmf", "leads"])
        self.assertEqual(s["journey_name"], "Onboarding + Lead list")
        store.set_doc("pmf/blooio", {"markdown": "# m", "status": "approved"}, "Juan")
        s = sessions.get({"id": s["id"]})["session"]
        self.assertEqual(s["steps"][1]["state"], "done")

    def test_companies_step(self):
        """A signal check started in the session shows on the lead list step, read live from the check."""
        s = sessions.create({"client": "Clear-Tech", "journey": "campaign", "who": "Juan"})["session"]
        self.assertEqual([x["key"] for x in s["steps"]], ["leads", "copy", "setup"])
        self.assertEqual(s["next"]["key"], "leads")
        j = store.save_job({"kind": "signals", "search_id": "", "client": "Clear-Tech", "status": "running", "stage": "waiting",
                            "created_by": "Juan", "state": {"questions": [{"key": "ai", "label": "AI", "question": "?"}], "fixed": [], "rule": "all"}})
        s = sessions.update({"id": s["id"], "signal_job_id": j["id"], "who": "Juan"})["session"]
        self.assertEqual(s["steps"][0]["state"], "waiting")
        self.assertTrue(s["steps"][0]["label"].startswith("Target companies: "))
        self.assertEqual(s["steps"][0]["url"], f"/signals.html#{j['id']}")
        self.assertFalse(s["companies_done"])
        store.add_rows(j["id"], [{"domain": "a.com", "answers": {"ai": {"verdict": "yes"}}}, {"domain": "b.com", "answers": {"ai": {"verdict": "no"}}}], 0, "done")
        store.save_job({**j, "status": "done", "stage": "done"})
        s = sessions.get({"id": s["id"]})["session"]
        self.assertEqual(s["steps"][0]["state"], "doing")
        self.assertIn("1 company passes", s["steps"][0]["label"])
        self.assertTrue(s["companies_done"])
        self.assertEqual(s["signal_job_id"], j["id"])

    def test_brief_saved_and_prefill(self):
        """The lead list brief is saved on the session; a company option never lists an industry as both in and out."""
        import targeting
        s = sessions.create({"client": "Clear-Tech", "journey": "leads", "who": "Juan"})["session"]
        self.assertFalse(s["hint_due"])
        brief = {"text": "COOs at US banks hiring data engineers", "route": "jobs", "spec": {"titles": {"include": ["COO"]}}}
        s = sessions.update({"id": s["id"], "brief": brief, "who": "Juan"})["session"]
        self.assertEqual(s["brief"]["route"], "jobs")
        o = targeting.prefill({"source": "website", "aiark": {"industries": ["Banking", "Software Development"], "industries_not": ["Software Development"],
                                                              "us_only": True, "employee_presets": ["201-500"], "revenue": "10M+"}, "questions": [{"label": "AI", "question": "?"}]})
        self.assertEqual(o["aiark"]["industry"], {"include": ["Banking"], "exclude": ["Software Development"]})
        self.assertEqual(o["aiark"]["hq_location"]["include"][0]["country"], "United States")


if __name__ == "__main__":
    unittest.main()
