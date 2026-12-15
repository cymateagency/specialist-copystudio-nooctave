"""Production safety of the store and the job runner: full-precision timestamps, a dropped connection reopened,
the cron never starting a step it can't finish, and progress saved before a step can be cut off."""
import sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
import store  # noqa: E402
import jobs  # noqa: E402
import smartsetup  # noqa: E402


class Cut(BaseException):
    """The function's time limit: nothing after it runs, not even jobs.step's final save."""


class StoreProdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        store.reset()
        self.tmp.cleanup()

    def test_no_single_precision_columns(self):
        # Postgres REAL is 4 bytes: today's epoch seconds would be off by up to a minute, and the job lock with them
        self.assertFalse([s for s in store.SCHEMA if " REAL" in s])
        self.assertTrue(all("DOUBLE PRECISION" in s for s in store.SCHEMA if "_at " in s or "lock_until" in s))

    def test_dropped_connection_is_opened_again(self):
        store.set_doc("a", {"x": 1})
        store._conn.close()                      # what Neon does to an idle connection
        self.assertEqual(store.get_doc("a")["data"], {"x": 1})
        j = store.save_job({"kind": "list", "status": "running", "stage": "x", "state": {}})
        store._conn.close()
        self.assertTrue(store.lock_job(j["id"], 60))
        self.assertFalse(store.lock_job(j["id"], 60))   # still a real lock after the reconnect

    def test_cron_only_starts_steps_that_can_finish(self):
        made = [store.save_job({"kind": k, "status": "running", "stage": "x", "state": {}}) for k in ("emails", "list", "setup")]
        now = [1000.0]
        seen = []

        def fake_step(args, budget=None):
            seen.append((args["id"], budget))
            now[0] += budget + jobs.OVERRUN          # the worst case: the whole budget and a slow last call
            return {"job": {"id": args["id"]}}
        with mock.patch.object(jobs, "step", fake_step):
            out = jobs.run_due(clock=lambda: now[0])
        self.assertEqual([i for i, _ in seen], [made[0]["id"]])   # the oldest first, and only what fits
        self.assertEqual(out["next_minute"], [made[1]["id"], made[2]["id"]])
        self.assertLessEqual(now[0] - 1000.0, jobs.CRON_SECONDS)
        self.assertLessEqual(max(jobs.BUDGET.values()) + jobs.OVERRUN, 300)   # api/jobs.py maxDuration

    def test_cron_steps_least_recently_stepped_first(self):
        a = store.save_job({"kind": "list", "status": "running", "stage": "x", "state": {}})
        b = store.save_job({"kind": "list", "status": "running", "stage": "x", "state": {}})
        store.save_job(a)                          # a was just stepped: b goes first
        self.assertEqual([j["id"] for j in store.list_jobs(status="running", oldest_first=True)], [b["id"], a["id"]])

    def test_cut_off_build_never_creates_a_second_campaign(self):
        posts = []

        class SL:
            def post(self, path, body):
                posts.append(path)
                if path == "/campaigns/create":
                    return {"id": 100}
                if path.endswith("/settings"):
                    raise Cut()
                return {"ok": True}
        job = store.save_job({"kind": "setup", "client": "Blooio", "status": "running", "stage": "build",
                              "state": {"spec": {"name": "X", "subsequence": {"mode": "none"}}, "steps": [], "schedule": {},
                                        "account_ids": [5]}})
        with mock.patch.object(smartsetup, "SL_FOR", lambda c: SL()), self.assertRaises(Cut):
            smartsetup.step(job, 200)
        saved = store.get_job(job["id"])["state"]
        self.assertEqual(saved["campaign_id"], 100)
        self.assertEqual(saved["done"], ["create", "schedule"])
        posts.clear()

        class SL2(SL):
            def post(self, path, body):
                posts.append(path)
                return {"ok": True}
        with mock.patch.object(smartsetup, "SL_FOR", lambda c: SL2()), mock.patch.object(smartsetup, "_leads", lambda j: ([], {})):
            smartsetup.step(store.get_job(job["id"]), 200)
        self.assertNotIn("/campaigns/create", posts)
        self.assertNotIn("/campaigns/100/schedule", posts)
        self.assertEqual(posts[0], "/campaigns/100/settings")

    def test_no_literal_percent_in_sql(self):
        # psycopg reads a bare % in a query as a placeholder: SQLite accepts it, Postgres fails with ProgrammingError
        import re
        for f in list((ROOT / "lib").glob("*.py")) + list((ROOT / "api").glob("*.py")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                for sql in re.findall(r'"((?:SELECT|INSERT|UPDATE|DELETE)[^"]*)"', line):
                    self.assertNotRegex(sql.replace("%s", ""), r"%", f"{f.name}:{n}")


if __name__ == "__main__":
    unittest.main()
