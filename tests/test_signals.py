"""Company signals end to end with every outside call faked: websites, Claude (site answers and web search), AI Ark
company and people search. Then the people search limited to the companies that passed, cut into groups of 300
companies, and the signal carried onto each lead and into the CSV."""
import csv, io, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
os.environ.pop("DATABASE_URL", None)
import store  # noqa: E402
import signals  # noqa: E402
import sources  # noqa: E402
import jobs  # noqa: E402
import leads  # noqa: E402
import listbuild  # noqa: E402
import emailrun  # noqa: E402

Q = [{"label": "AI adoption", "question": "Does the company show it adopted an AI tool?"}]


class FakeReader:
    """example sites: 'ai' sites mention a named AI tool, 'blocked' sites answer 403, the rest say nothing about AI."""
    class ReadError(Exception):
        pass

    def __init__(self):
        self.gets = 0

    def _get(self, url, timeout=12):
        self.gets += 1
        if "blocked" in url:
            raise self.ReadError("the site answered 403")
        body = "<html><title>Co</title><p>We launched Beacon, our AI assistant for borrowers. " if url.split("//")[1].startswith("ai") \
            else "<html><title>Co</title><p>We are an innovative, data-driven lender serving families for decades. "
        return url, "text/html", (body + "More words about the company and its long history. " * 10 + "</p></html>").encode()

    def _html_text(self, raw):
        import reader
        return reader._html_text(raw)


def fake_site(company, questions, pages):
    text = " ".join(p["text"] for p in pages)
    out = {}
    for q in questions:
        if "Beacon" in text:
            out[q["key"]] = {"key": q["key"], "verdict": "yes", "signal": "Beacon AI assistant",
                             "evidence_quote": "We launched Beacon, our AI assistant for borrowers.", "source_url": pages[0]["url"]}
        elif "fakequote" in company["domain"]:
            out[q["key"]] = {"key": q["key"], "verdict": "yes", "signal": "made up", "evidence_quote": "We built an AI robot army", "source_url": ""}
        else:
            out[q["key"]] = {"key": q["key"], "verdict": "no", "signal": "", "evidence_quote": "", "source_url": ""}
    return out, 0.001


SEARCHED = []


def fake_search(company, questions):
    SEARCHED.append(company["domain"])
    hit = "blocked-ai" in company["domain"]
    return ({q["key"]: {"key": q["key"], "verdict": "yes" if hit else "no", "signal": "AI fraud tool" if hit else "",
                        "evidence_quote": "launched an AI fraud tool" if hit else "", "source_url": "https://news.example/x"}
             for q in questions}, 0.022, 2)


class SignalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")
        SEARCHED.clear()
        self.reader = FakeReader()
        self.p = [mock.patch.object(signals, "_reader", lambda: self.reader), mock.patch.object(signals, "ask_site", fake_site),
                  mock.patch.object(signals, "ask_search", fake_search)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        store.reset()
        self.tmp.cleanup()

    def test_parse_list(self):
        rows = signals.parse_list("Company,Website\nGusto,https://www.gusto.com/about\nSynovus,synovus.com\nDup,gusto.com\nBad,not a site\n")
        self.assertEqual([(r["domain"], r["name"]) for r in rows], [("gusto.com", "Gusto"), ("synovus.com", "Synovus")])
        self.assertEqual([r["domain"] for r in signals.parse_list("acme.io\nhttp://WWW.Foo.co.uk/x?y=1\n\nacme.io")], ["acme.io", "foo.co.uk"])
        with self.assertRaises(signals.JobError):
            signals.clean_questions([])
        with self.assertRaises(signals.JobError):
            signals.clean_questions(Q * 4)
        self.assertEqual(signals.clean_questions(Q)[0]["key"], "ai_adoption")

    def test_check_rules(self):
        q = signals.clean_questions(Q)
        yes = signals.check({"domain": "ai1.com"}, q)
        self.assertEqual((yes["answers"]["ai_adoption"]["verdict"], yes["answers"]["ai_adoption"]["via"]), ("yes", "site"))
        self.assertEqual(SEARCHED, [])                                      # a clear site answer needs no search
        no = signals.check({"domain": "plain.com"}, q)
        self.assertEqual(no["answers"]["ai_adoption"]["verdict"], "no")
        self.assertEqual(SEARCHED, [])
        blocked = signals.check({"domain": "blocked-ai.com"}, q)             # site blocks: the web search answers
        self.assertEqual((blocked["answers"]["ai_adoption"]["verdict"], blocked["answers"]["ai_adoption"]["via"]), ("yes", "search"))
        self.assertEqual(blocked["searches"], 2)
        fake = signals.check({"domain": "fakequote.com"}, q)                 # quote not on the page: not a yes, search checks
        self.assertEqual((fake["answers"]["ai_adoption"]["verdict"], fake["answers"]["ai_adoption"]["via"]), ("no", "search"))
        self.assertIn("fakequote.com", SEARCHED)
        off = signals.check({"domain": "blocked2.com"}, q, search="off")    # nothing read, nothing searched: couldn't check
        self.assertEqual(off["answers"]["ai_adoption"]["verdict"], "unchecked")
        again = self.reader.gets
        signals.check({"domain": "ai1.com"}, q)                             # the site is kept: not read twice
        self.assertEqual(self.reader.gets, again)
        deep = signals.check({"domain": "plain2.com"}, q, search="always_on_no")
        self.assertIn("plain2.com", SEARCHED)
        self.assertEqual(deep["answers"]["ai_adoption"]["verdict"], "no")

    def run_job(self, jid, n=40):
        for _ in range(n):
            j = store.get_job(jid)
            if j["status"] != "running" or j["stage"] == "waiting":
                return j
            jobs.step({"id": jid})
        return store.get_job(jid)

    def test_trial_then_full_run(self):
        doms = [f"ai{i}.com" if i % 3 == 0 else (f"blocked-ai{i}.com" if i % 3 == 1 else f"plain{i}.com") for i in range(30)]
        args = {"kind": "signals", "client": "Clear-Tech", "campaign": "Tier 2", "questions": Q, "source": {"type": "list", "text": "\n".join(doms)}}
        p = jobs.plan(args)["plan"]
        self.assertEqual((p["companies"], p["trial"]), (30, 20))
        self.assertNotIn("_rows", p)
        with self.assertRaises(jobs.JobError):
            jobs.create({**args, "who": "Juan"})                             # cost not confirmed
        j = jobs.create({**args, "who": "Juan", "confirm": True})["job"]
        j = self.run_job(j["id"])
        self.assertEqual(j["stage"], "waiting")                              # only the trial ran
        v = jobs.get({"id": j["id"]})["job"]
        self.assertEqual(len(v["trial_rows"]), 20)
        self.assertEqual(v["full_estimate"]["companies"], 10)
        self.assertGreater(v["full_estimate"]["per_company"], 0)
        # the CSM changes the question: the trial runs again without reading the sites again
        gets = self.reader.gets
        jobs.act({"id": j["id"], "do": "retry_trial", "who": "Juan", "questions": [{"label": "AI tool", "question": "Named AI tool?"}]})
        j = self.run_job(j["id"])
        self.assertEqual(self.reader.gets, gets)
        self.assertEqual(j["state"]["questions"][0]["key"], "ai_tool")
        with self.assertRaises(jobs.JobError):
            jobs.act({"id": j["id"], "do": "approve_trial", "who": "Juan"})  # the rest's cost not confirmed
        jobs.act({"id": j["id"], "do": "approve_trial", "who": "Juan", "confirm": True})
        j = self.run_job(j["id"])
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        v = jobs.get({"id": j["id"]})["job"]
        self.assertEqual(v["summary"]["checked"], 30)
        self.assertEqual(v["summary"]["passing"], 20)                        # 10 from their own site, 10 from search
        self.assertEqual(v["summary"]["yes_found_on"], {"site": 10, "search": 10})
        self.assertEqual(len(signals.passing_domains(j["id"])), 20)
        rows = jobs.signal_rows({"id": j["id"], "passing": True})["rows"]
        self.assertTrue(all(r["passes"] for r in rows))
        out = list(csv.DictReader(io.StringIO(jobs.csv_({"id": j["id"], "rows": "passing"})["csv"])))
        self.assertEqual(len(out), 20)
        self.assertTrue(all(r["ai_tool"] == "yes" and r["ai_tool_evidence"] for r in out))

    def test_aiark_companies(self):
        pages = []

        def ark(method, url, body):
            self.assertTrue(url.endswith("/companies"))
            self.assertIn("industries", body["account"])
            pages.append(body["page"])
            start = body["page"] * body["size"]
            n = 250 if body["size"] > 1 else 1
            content = [{"id": f"c{i}", "summary": {"name": f"Co {i}"}, "link": {"domain": f"ai{i}.com" if i % 2 else ""}}
                       for i in range(start, min(start + body["size"], 250))] if n > 1 else []
            return 200, {"totalElements": 250, "content": content}
        spec = {"industry": {"include": ["financial services"]}}
        with mock.patch.object(sources, "ark_http", ark):
            p = jobs.plan({"kind": "signals", "questions": Q, "source": {"type": "aiark", "spec": spec, "limit": 200}})["plan"]
            self.assertEqual((p["companies"], p["aiark_total"]), (200, 250))
            self.assertEqual(p["aiark_credits"], 20.1)                       # 0.1 a company, plus the count
            j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": Q,
                             "source": {"type": "aiark", "spec": spec, "limit": 200}})["job"]
            self.assertEqual(j["stage"], "collect")
            j = self.run_job(j["id"])
        self.assertEqual(j["stage"], "waiting", j["state"].get("error"))
        self.assertEqual(j["state"]["companies"], 125)                       # companies without a website are left out
        self.assertAlmostEqual(j["state"]["spend"]["aiark_credits"], 25.1)   # 250 companies returned + the count
        with self.assertRaises(signals.JobError):
            sources.company_body({"titles": {"include": ["CEO"]}})          # people filters alone can't find companies

    def test_aiark_companies_past_10k(self):
        """AI Ark browses a search only to its first 10,000: a bigger list is cut by headcount and browsed part by part."""
        staff = [(i % 4000) + 1 for i in range(25000)]                      # 25,000 companies, 1 to 4,000 employees

        def ark(method, url, body):
            r = ((body.get("account") or {}).get("employeeSize") or {}).get("range") or [{"start": 1}]
            lo, hi = r[0]["start"], r[0].get("end", 10 ** 9)
            ids = [i for i, s in enumerate(staff) if lo <= s <= hi]
            start = body["page"] * body["size"]
            if start >= 10000:
                return 400, {"error": "results can be browsed up to the first 10,000. narrow your filters to see more."}
            content = [{"id": f"c{i}", "summary": {"name": f"Co {i}", "staff": {"total": staff[i]}}, "link": {"domain": f"c{i}.com"}}
                       for i in ids[start:start + body["size"]]]
            return 200, {"totalElements": len(ids), "content": content}
        spec = {"industry": {"include": ["financial services"]}}
        with mock.patch.object(sources, "ark_http", ark):
            p = jobs.plan({"kind": "signals", "questions": Q, "source": {"type": "aiark", "spec": spec, "limit": 15000}})["plan"]
            self.assertEqual(p["companies"], 15000)
            self.assertIn("cut by company headcount", p["note"])
            j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": Q,
                             "source": {"type": "aiark", "spec": spec, "limit": 15000}})["job"]
            for _ in range(400):
                j = store.get_job(j["id"])
                if j["stage"] != "collect" or j["status"] != "running":
                    break
                jobs.step({"id": j["id"]})
        self.assertEqual(j["stage"], "trial", j["state"].get("error"))
        self.assertGreaterEqual(j["state"]["companies"], 14900)
        self.assertLessEqual(j["state"]["companies"], 15000)
        self.assertGreater(len(j["state"]["collect"]["slices"]), 1)
        doms = [r["domain"] for r in store.get_rows(j["id"])]
        self.assertEqual(len(doms), len(set(doms)))                         # no company twice

    def test_job_posts(self):
        """Hiring companies: one row per company with its newest post as the signal; no domain on the post -> LinkedIn lookup."""
        posts = []
        for i in range(30):
            co = {"id": f"co{i % 12}", "name": f"Hiring {i % 12}", "linkedin": f"https://www.linkedin.com/company/hiring-{i % 12}/"}
            if i % 12 < 9:
                co["domains"] = [f"hiring{i % 12}.com"]
            posts.append({"id": str(1000 + i), "title": "Sales Development Representative", "posted_at": "2026-11-20",
                          "url": f"https://www.linkedin.com/jobs/view/{1000 + i}", "location": {"raw": "Austin, TX"}, "company": co})
        seen = {}

        def ark(method, url, body):
            if url.endswith("/job-posts"):
                seen["job"] = body
                start = body["page"] * body["size"]
                return 200, {"totalElements": len(posts), "content": posts[start:start + body["size"]]}
            if url.endswith("/companies"):                                  # LinkedIn lookup for posts with no domain
                links = body["account"]["linkedin"]["any"]["include"]
                found = [{"id": "x", "summary": {"name": "n"}, "link": {"domain": "hiring9.com", "linkedin": "https://linkedin.com/company/hiring-9"}}]
                return 200, {"totalElements": 1, "content": [f for f in found if sources.clean_linkedin(f["link"]["linkedin"]) in links]}
            raise AssertionError(url)
        f = {"titles": ["sales development representative"], "location": ["United States"], "days": 30, "max_posts": 500}
        with mock.patch.object(sources, "ark_http", ark):
            p = jobs.plan({"kind": "signals", "questions": [], "source": {"type": "jobs", "jobs": f}})["plan"]
            self.assertEqual((p["posts_total"], p["trial"]), (30, 0))
            self.assertEqual(p["full_cost"]["usd"], 0)                       # no questions: no Claude
            jb = seen["job"]["job"]
            self.assertEqual(jb["hiringModel"], "DIRECT")
            self.assertIn("start", jb["postedAt"]["range"])
            self.assertIn("start", jb["expiredAt"]["range"])                 # still open
            j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": [],
                             "source": {"type": "jobs", "jobs": f}})["job"]
            j = self.run_job(j["id"])
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        doms = sorted(signals.passing_domains(j["id"]))
        self.assertEqual(doms, sorted([f"hiring{i}.com" for i in range(10)]))   # 9 from posts + 1 looked up; 2 left out
        self.assertTrue(any("2 hiring companies have no website" in n for n in j["state"]["notes"]))
        a = signals.answers_by_domain(j["id"])["hiring0.com"]["hiring"]
        self.assertEqual((a["verdict"], a["via"]), ("yes", "job post"))
        self.assertIn("Sales Development Representative", a["signal"])
        self.assertAlmostEqual(j["state"]["spend"]["aiark_credits"], 3.1)    # 30 posts + 1 company looked up
        out = list(csv.DictReader(io.StringIO(jobs.csv_({"id": j["id"], "rows": "passing"})["csv"])))
        self.assertEqual(len(out), 10)
        self.assertTrue(out[0]["hiring_link"].startswith("https://www.linkedin.com/jobs/view/"))
        # with a question too: the trial runs and the hiring signal stays on every company
        with mock.patch.object(sources, "ark_http", ark):
            j2 = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": Q,
                              "source": {"type": "jobs", "jobs": f}})["job"]
            j2 = self.run_job(j2["id"])
        self.assertEqual(j2["stage"], "waiting")
        r = store.get_rows(j2["id"], ["done"])[0]
        self.assertEqual(set(r["answers"]), {"hiring", "ai_adoption"})
        jobs.act({"id": j2["id"], "do": "retry_trial", "who": "Juan"})
        r = store.get_rows(j2["id"], ["todo"])[0]
        self.assertEqual(set(r["answers"]), {"hiring"})                      # a new trial keeps the job post

    def test_discolike(self):
        calls = []

        def disco(path, params):
            calls.append((path, params))
            if path == "/count":
                self.assertNotIn("domain", params)                           # count takes no lookalikes
                return 200, {"count": 800}
            n = params["max_records"]
            return 200, [{"domain": f"look{i}.com", "name": f"Look {i}", "employees": "51-200", "similarity": 80,
                          "industry_groups": {"SOFTWARE": 0.9}} for i in range(n)]
        f = {"domains": ["https://www.gusto.com", "rippling.com"], "phrases": ["payroll"], "country": ["US"], "max_records": 50}
        with mock.patch.object(sources, "disco_http", disco):
            p = jobs.plan({"kind": "signals", "questions": Q, "source": {"type": "discolike", "discolike": f}})["plan"]
            self.assertEqual((p["companies"], p["discolike_usd"], p["discolike_match"]), (50, 0.25, 800))
            j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": Q,
                             "source": {"type": "discolike", "discolike": f}})["job"]
            j = self.run_job(j["id"])
        self.assertEqual(j["stage"], "waiting", j["state"].get("error"))
        self.assertEqual(j["state"]["companies"], 50)
        self.assertEqual(j["state"]["spend"]["discolike_usd"], 0.25)
        disc = [c for c in calls if c[0] == "/discover"][0][1]
        self.assertEqual(disc["domain"], ["gusto.com", "rippling.com"])
        with self.assertRaises(signals.JobError):
            sources.disco_params({})
        # expanding outreach: no questions, the companies this client already got leads from are skipped, and so are the seeds
        store.put_person("p1", {"domain": "look3.com", "email": "a@look3.com"})
        store.mark_used("p1", "Clear-Tech", "Old campaign", "s1")
        calls.clear()

        def disco2(path, params):
            calls.append((path, params))
            return 200, [{"domain": d} for d in ("gusto.com", "look3.com", "look4.com", "look5.com")]
        with mock.patch.object(sources, "disco_http", disco2):
            j = jobs.create({"kind": "signals", "client": "clear-tech", "who": "Juan", "confirm": True, "questions": [],
                             "source": {"type": "discolike", "discolike": {"domains": ["gusto.com"], "max_records": 5}}})["job"]
            j = self.run_job(j["id"])
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        self.assertIn("look3.com", calls[0][1]["exclude_domain"])           # asked DiscoLike not to return it
        self.assertEqual(sorted(signals.passing_domains(j["id"])), ["look4.com", "look5.com"])
        self.assertTrue(any("already got leads from" in n for n in j["state"]["notes"]))

    def test_discolike_filters(self):
        f = {"domains": ["gusto.com"], "not_like": ["adp.com"], "country": ["us"], "states": ["Texas", "CA"],
             "categories": ["software", "HUMAN_RESOURCES"], "categories_not": ["STAFFING_SOMETHING"]}
        with self.assertRaisesRegex(signals.JobError, "Unknown DiscoLike industry"):
            sources.disco_params(f)
        f["categories_not"] = ["IT_SERVICES"]
        f.update(business_model=["b2b"], revenue="10-100M", tech=["https://www.salesforce.com"], tech_not=["workday.com"],
                 min_similarity="70", relevance="max_relevance", employee_range="51,1000",
                 advanced="geo=30.27,-97.74,30mi;40.7,-74.0,20mi\nlanguage=en\nstart_date=2015-01-01")
        p = sources.disco_params(f, skip={"used.com"})
        self.assertEqual((p["domain"], p["negate_domain"], p["country"], p["state"]), (["gusto.com"], ["adp.com"], ["US"], ["Texas", "CA"]))
        self.assertEqual((p["category"], p["negate_category"], p["business_model"]), (["SOFTWARE", "HUMAN_RESOURCES"], ["IT_SERVICES"], ["B2B"]))
        self.assertEqual((p["revenue_range"], p["tech_stack"], p["negate_tech_stack"]), ("10000000,100000000", ["salesforce.com"], ["workday.com"]))
        self.assertEqual((p["min_similarity"], p["relevance"], p["exclude_domain"]), (70, "MAX_RELEVANCE", ["used.com"]))
        self.assertEqual(p["geo"], ["30.27,-97.74,30mi", "40.7,-74.0,20mi"])   # ";" separates values, commas stay inside
        self.assertEqual((p["language"], p["start_date"]), (["en"], "2015-01-01"))
        c = sources.disco_params(f, for_count=True)                         # the free count: filters only
        for k in ("domain", "negate_domain", "relevance", "max_records", "min_similarity", "exclude_domain"):
            self.assertNotIn(k, c)
        self.assertEqual(c["category"], ["SOFTWARE", "HUMAN_RESOURCES"])
        with self.assertRaisesRegex(signals.JobError, "exactly one country"):
            sources.disco_params({"domains": ["a.com"], "country": ["US", "CA"], "states": ["Texas"]})
        for bad in ("valid_mx=true", "exclude_domain=a.com", "max_records=9000", "nonsense"):
            with self.assertRaises(signals.JobError):
                sources.disco_params({"domains": ["a.com"], "advanced": bad})
        self.assertNotIn("relevance", sources.disco_params({"domains": ["a.com"], "relevance": "NONE"}))

    def test_list_without_questions(self):
        j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": [],
                         "source": {"type": "list", "text": "a.com\nb.com"}})["job"]
        self.assertEqual(j["status"], "done")
        self.assertEqual(sorted(signals.passing_domains(j["id"])), ["a.com", "b.com"])
        b = leads.build({"titles": {"include": ["CEO"]}, "signal_job": j["id"]})
        self.assertEqual(b["api_body"]["account"]["domain"]["any"]["include"], ["a.com", "b.com"])
        with mock.patch.dict(os.environ, {"DISCOLIKE_API_KEY": ""}), \
                mock.patch("common._field", side_effect=SystemExit("no value")):
            with self.assertRaisesRegex(signals.JobError, "DiscoLike API Key"):
                sources.discolike_key()

    def test_people_at_passing_companies(self):
        doms = [f"ai{i}.com" for i in range(650)]
        j = jobs.create({"kind": "signals", "client": "Clear-Tech", "who": "Juan", "confirm": True, "questions": Q,
                         "source": {"type": "list", "text": "\n".join(doms + ["plain1.com"])}})["job"]
        j = self.run_job(j["id"], 200)
        jobs.act({"id": j["id"], "do": "approve_trial", "who": "Juan", "confirm": True})
        j = self.run_job(j["id"], 400)
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        b = leads.build({"titles": {"include": ["CEO"]}, "signal_job": j["id"]})
        inc = b["api_body"]["account"]["domain"]["any"]["include"]
        self.assertEqual(len(inc), 650)
        self.assertNotIn("plain1.com", inc)
        self.assertTrue(any("650 companies" in n for n in b["api_only"]))
        chunks = leads.domain_chunks(b["api_body"])
        self.assertEqual([len(c["account"]["domain"]["any"]["include"]) for c in chunks], [300, 300, 50])
        self.assertEqual(chunks[0]["contact"], b["api_body"]["contact"])

        # AI Ark: 3 people at every company; a search over more than 300 companies is several searches
        def people_for(body):
            ds = body["account"]["domain"]["any"]["include"]
            if len(ds) > 300:
                raise AssertionError("more than 300 domains in one AI Ark search")
            return [{"id": f"{d}-{k}", "profile": {"first_name": "P", "last_name": d, "title": "CEO"}, "link": {},
                     "company": {"summary": {"name": d}, "link": {"domain": d}}} for d in ds for k in range(3)]

        def ark(method, url, body):
            rows = people_for(body)
            return 200, {"totalElements": len(rows), "content": rows[body["page"] * body["size"]:(body["page"] + 1) * body["size"]]}
        with mock.patch.object(leads, "HTTP", ark):
            total, rows, _ = leads.search_page(b["api_body"], 0)
            self.assertEqual(total, 1950)
            _, rows9, _ = leads.search_page(b["api_body"], 9)                # pages run on into the second group
            self.assertEqual(rows9[0]["domain"], "ai300.com")

        # the full list: one export per group of 300 companies, and each lead carries its company's signal
        exports = []

        def tools(method, url, body=None, headers=None, timeout=90):
            if url.endswith("/people"):
                return 200, {"totalElements": len(people_for(body))}
            if url.endswith("/people/export"):
                exports.append(body)
                return 200, {"trackId": f"t{len(exports)}"}
            if "/statistics" in url:
                return 200, {"state": "DONE", "statistics": {}}
            if "/inquiries" in url:
                e = exports[int(url.split("/export/t")[1].split("/")[0]) - 1]
                ps = people_for(e)[:e["size"]]
                for p in ps:
                    p["email"] = {"output": [{"address": f"{p['id']}@{p['company']['link']['domain']}", "status": "VALID"}]}
                return 200, {"content": ps, "last": True}
            if url.startswith(listbuild.SL + "/campaigns/?"):
                return 200, []
            raise AssertionError(url)
        s = store.save_search({"client": "Clear-Tech", "campaign": "Tier 2", "status": "approved", "created_by": "Juan",
                               "api_body": b["api_body"], "total": 1950, "n": 650, "spec": {"signal_job": j["id"]}, "events": []})
        with mock.patch.object(listbuild, "http", tools), mock.patch.object(listbuild, "key", lambda n: "k"), \
                mock.patch.object(listbuild, "smartlead_key", lambda c: "slk"), mock.patch.object(listbuild, "webhook", lambda: "https://hook"):
            p = jobs.plan({"kind": "list", "search_id": s["id"], "n": 650})["plan"]
            self.assertEqual([x["n"] for x in p["slices"]], [300, 300, 50])
            self.assertTrue(all("body" not in x for x in p["slices"]))      # bodies stay on the server
            lj = jobs.create({"kind": "list", "search_id": s["id"], "n": 650, "who": "Juan", "confirm": True})["job"]
            for _ in range(80):
                x = store.get_job(lj["id"])
                if x["status"] != "running":
                    break
                x["state"]["next_check"] = 0
                store.save_job(x)
                jobs.step({"id": lj["id"]})
        lj = store.get_job(lj["id"])
        self.assertEqual(lj["status"], "done", lj["state"].get("error"))
        self.assertEqual(len(exports), 3)
        self.assertTrue(all(len(e["account"]["domain"]["any"]["include"]) <= 300 for e in exports))
        ready = store.get_rows(lj["id"], ["ready"])
        self.assertEqual(len(ready), 650)
        self.assertEqual(ready[0]["signals"]["ai_adoption"]["signal"], "Beacon AI assistant")
        out = list(csv.DictReader(io.StringIO(listbuild.csv_text(lj["id"]))))
        self.assertEqual(out[0]["signal_ai_adoption"], "Beacon AI assistant")
        self.assertIn("Beacon", out[0]["signal_ai_adoption_evidence"])


if __name__ == "__main__":
    unittest.main()
