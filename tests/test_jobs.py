"""The big-list pipeline end to end with every outside tool faked: bulk export, Smartlead dedupe, clean, waterfall,
per-lead emails (sample gate), and the Smartlead setup (always a draft)."""
import csv, io, json, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "stages" / "3-copy"))
import store  # noqa: E402
import jobs  # noqa: E402
import listbuild  # noqa: E402
import emailrun  # noqa: E402
import smartsetup  # noqa: E402


def person(i, first, title, email=None, status=None, mx=None, domain=None):
    return {"id": f"p{i}", "profile": {"first_name": first, "last_name": "X", "title": title},
            "link": {"linkedin": f"https://linkedin.com/in/p{i}"}, "location": {"default": "US"},
            "company": {"summary": {"name": f"Co{i}", "industry": "Restaurants", "staff": {"total": 300}},
                        "link": {"domain": domain or f"co{i}.com"}},
            "email": {"output": [{"address": email, "status": status, "mx": {"record": mx}}]} if email else {}}


PEOPLE = [
    person(1, "Ann", "VP Marketing", "ann@co1.com", "VALID"),                        # ready straight from AI Ark
    person(2, "Bob", "Director of CRM"),                                            # LeadMagic finds it, MV ok
    person(3, "Cat", "Head of Digital"),                                            # Icypeas finds it, MV catch_all, BounceBan deliverable
    person(4, "Dan", "CMO"),                                                        # nobody finds it
    person(5, "Eve", "VP Marketing", "eve@co5.com", "VALID", mx="mx.pphosted.com"),  # held: Proofpoint
    person(6, "Fay", "Marketing Intern", "fay@co6.com", "VALID"),                   # off-target title
    person(7, "Gus", "VP Marketing", "old@co7.com", "VALID"),                       # already in a client campaign
    person(1, "Ann", "VP Marketing", "ann@co1.com", "VALID"),                        # duplicate
]


class FakeTools:
    def __init__(self):
        self.calls = []
        self.bb_polls = 0

    def __call__(self, method, url, body=None, headers=None, timeout=90):
        self.calls.append((method, url.split("?")[0]))
        if url.endswith("/people/export"):
            return 200, {"trackId": "t1"}
        if "/statistics" in url:
            return 200, {"state": "DONE", "statistics": {"total": len(PEOPLE)}}
        if "/inquiries" in url:
            return 200, {"content": PEOPLE, "last": True}
        if url.startswith(listbuild.SL + "/campaigns/?"):
            return 200, [{"id": 1, "name": "ColdOutreach_Old"}, {"id": 2, "name": "ColdOutreach_Subsequence"}]
        if "/leads-export" in url:
            return 200, "email,first_name\nold@co7.com,Gus\n"
        if "leadmagic" in url:
            return 200, ({"status": "valid", "email": "bob@co2.com", "credits_consumed": 1} if body["first_name"] == "Bob" else {"status": "not_found", "credits_consumed": 0})
        if "icypeas.com/api/email-search" in url:
            return 200, {"item": {"_id": "icy-" + body["firstname"]}}
        if "bulk-single-searchs/read" in url:
            if body["id"] == "icy-Cat":
                return 200, {"items": [{"status": "DEBITED", "results": {"emails": [{"email": "cat@co3.com"}]}}]}
            return 200, {"items": [{"status": "DEBITED_NOT_FOUND"}]}
        if "millionverifier" in url:
            return 200, {"result": "catch_all" if "cat%40" in url else "ok"}
        if "bounceban" in url:
            if "status" in url:
                self.bb_polls += 1
                return 200, {"result": "deliverable", "score": 90}
            return 200, {"status": "verifying", "id": "bb1"}
        raise AssertionError(f"unexpected call {method} {url}")


class FakeSL:
    def __init__(self):
        self.posts, self.seq = [], {}

    def get(self, path, params=None):
        if path == "/campaigns/":
            return [{"id": 9, "name": "ColdOutreach_Old"}, {"id": 77, "name": "ColdOutreach_Subsequence", "parent_campaign_id": 9}]
        if path.endswith("/email-accounts"):
            return [{"id": 5, "from_email": "a@x.com", "is_smtp_success": True, "is_imap_success": True}]
        if path == "/email-accounts/":  # every mailbox of the client, with its tags
            return [{"id": 5, "from_email": "a@x.com", "from_name": "Ana", "tags": [{"tag_name": "Main Batch"}], "is_smtp_success": True,
                     "is_imap_success": True}] if not (params or {}).get("offset") else []
        if path.endswith("/sequences"):
            cid = path.split("/")[2]
            if cid == "77":
                return [{"seq_number": 1, "subject": "", "email_body": "<div>Great, here is the link</div>", "seq_delay_details": {"delay_in_days": 1}}]
            return self.seq.get(cid, [])
        if path == "/campaigns/100":
            return {"name": "ColdOutreach_QSR_CMO_US_aiark_nov", "status": "DRAFTED", "track_settings": ["DONT_EMAIL_OPEN", "DONT_LINK_CLICK"],
                    "send_as_plain_text": True, "stop_lead_settings": "REPLY_TO_AN_EMAIL", "min_time_btwn_emails": 31, "max_leads_per_day": 444,
                    "scheduler_cron_value": {"tz": "America/Los_Angeles", "days": [1, 2, 3, 4, 5]}}
        if path == "/campaigns/101":
            return {"name": "ColdOutreach_Subsequence", "parent_campaign_id": 100}
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path, body):
        self.posts.append((path, body))
        if path == "/campaigns/create":
            return {"id": 100}
        if path == "/campaigns/create-subsequence":
            return {"id": 101}
        if path.endswith("/sequences"):
            cid = path.split("/")[2]
            self.seq[cid] = [{**s, "sequence_variants": s.get("seq_variants")} for s in body["sequences"]]
            return {"ok": True}
        if path.endswith("/leads"):
            return {"upload_count": len(body["lead_list"]), "total_leads": len(body["lead_list"])}
        return {"ok": True}


def drain(jid, n=30):
    for _ in range(n):
        j = store.get_job(jid)
        if j["status"] != "running" or j["stage"] in ("waiting",):
            return j
        j["state"]["next_check"] = 0
        for p in j["state"].get("parts") or []:
            p["next_check"] = 0
        store.save_job(j)
        store.q("UPDATE job_rows SET next_at=0")
        jobs.step({"id": jid})
    return store.get_job(jid)


class JobsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store.reset(Path(self.tmp.name) / "t.db")
        self.tools = FakeTools()
        self.p = [mock.patch.object(listbuild, "http", self.tools), mock.patch.object(listbuild, "key", lambda n: "k"),
                  mock.patch.object(listbuild, "smartlead_key", lambda c: "slk"), mock.patch.object(listbuild, "webhook", lambda: "https://hook")]
        for x in self.p:
            x.start()
        self.search = store.save_search({"client": "Blooio", "campaign": "QSR on AMB", "status": "approved", "created_by": "Juan",
                                         "api_body": {"account": {}}, "total": 8, "n": 8, "spec": {}, "events": []})

    def tearDown(self):
        for x in self.p:
            x.stop()
        store.reset()
        self.tmp.cleanup()

    def build_list(self):
        with self.assertRaises(jobs.JobError):
            jobs.create({"kind": "list", "search_id": self.search["id"], "n": 8, "who": "Juan"})  # no confirm
        j = jobs.create({"kind": "list", "search_id": self.search["id"], "n": 8, "who": "Juan", "confirm": True,
                         "title_not": "intern"})["job"]
        return drain(j["id"])

    def test_list(self):
        j = self.build_list()
        v = jobs.view(j)
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        ready = {r["email"] for r in store.get_rows(j["id"], ["ready"])}
        self.assertEqual(ready, {"ann@co1.com", "bob@co2.com", "cat@co3.com"})
        drops = v["summary"]["drops"]
        self.assertEqual(drops["duplicate"], 1)
        self.assertEqual(drops["off-target title"], 1)
        self.assertEqual(drops["already in a client campaign"], 1)
        self.assertEqual(drops["held: security gateway"], 1)
        self.assertEqual(drops["no email found"], 1)
        self.assertEqual(v["spend"], {"aiark": 8, "leadmagic": 1, "icypeas": 1, "millionverifier": 2, "bounceban": 1})
        # one export only, and the team database now knows these people were given to Blooio
        self.assertEqual(sum(1 for c in self.tools.calls if c[1].endswith("/people/export")), 1)
        self.assertEqual(set(store.used_ids("Blooio")), {"p1", "p2", "p3"})
        csv_text = jobs.csv_({"id": j["id"]})["csv"]
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_text)))), 3)
        # verify results are cached: a second job never pays MillionVerifier for the same email
        self.assertTrue(store.verify_cache_get("cat@co3.com"))

    def test_emails_and_setup(self):
        lj = self.build_list()
        store.set_doc("studios/blooio", {"plan": {"brief": "CLIENT: Blooio - iMessage for business"}, "prefs": [],
                                         "variants": [{"id": i, "tag": t, "len": ln, "current": 0, "versions": [{"subject": f"subj {i}", "email1": f"Hey {{{{first_name}}}}, {i}"}]}
                                                      for i, t, ln in (("A", "SHORT A", "SHORT"), ("B", "SHORT B", "SHORT"), ("M", "MEDIUM", "MEDIUM"))],
                                         "fu": {"current": 0, "versions": [{"followups": [{"delay_days": 3, "body": "Any thoughts?"}]}]}})
        calls = []

        def agent(client, variant, lead, brief, prefs):
            calls.append((variant["id"], lead["first"]))
            if lead["first"] == "Cat" and variant["id"] == "B" and len([c for c in calls if c == ("B", "Cat")]) == 1:
                return {"error": "Octave timed out"}
            return {"subject": f"{variant['id']} for {lead['first']}", "body": f"Hey {lead['first']}, line one.\n\nLine two from {{{{sender_first_name}}}}.", "confidence": "high"}
        with mock.patch.object(emailrun, "run_agent", agent), mock.patch.object(emailrun, "SAMPLE", 2):
            with self.assertRaises(jobs.JobError):
                jobs.create({"kind": "emails", "list_job_id": lj["id"], "who": "Juan", "confirm": True})  # no client approval
            ej = jobs.create({"kind": "emails", "list_job_id": lj["id"], "who": "Juan", "confirm": True, "client_approved_by": "Aria (email, Nov 23)"})["job"]
            ej = drain(ej["id"])
            self.assertEqual(ej["stage"], "waiting")          # sample written, nothing more until the CSM approves
            self.assertEqual(len(calls), 4)                   # 2 leads x 2 variants (the saved Medium is skipped)
            jobs.act({"id": ej["id"], "do": "approve_sample", "who": "Juan"})
            ej = drain(ej["id"])
            self.assertEqual(store.row_counts(ej["id"]), {"done": 2, "failed": 1})
            jobs.act({"id": ej["id"], "do": "retry_failed", "who": "Juan"})
            ej = drain(ej["id"])
            self.assertEqual(ej["status"], "done")
            self.assertEqual(store.row_counts(ej["id"]), {"done": 3})
        sl = FakeSL()
        spec = {"type": "ColdOutreach", "name": "ColdOutreach_QSR_CMO_US_aiark_nov", "source": "aiark_us_net_new",
                "signature": {"closers": ["Appreciate it", "Thanks"], "titles": ["Partnerships"], "website": "blooio.com"},
                "mailboxes": {"source_campaign_id": 9}, "subsequence": {"mode": "clone", "source_campaign_id": 77},
                "schedule": {"max_new_leads_per_day": 444, "end_hour": "16:00"}}
        with mock.patch.object(smartsetup, "SL_FOR", lambda c: sl):
            sj = jobs.create({"kind": "setup", "email_job_id": ej["id"], "who": "Juan", "confirm": True, "spec": spec})["job"]
            sj = drain(sj["id"])
            self.assertEqual(sj["stage"], "waiting")
            self.assertEqual(sl.posts, [])                    # the plan creates nothing
            st = sj["state"]
            self.assertFalse([c for c in st["checks"] if c["status"] == "fail"], st["checks"])
            self.assertEqual(st["leads_ready"], 3)
            # the default: mailboxes by the Main Batch tag (this path once crashed the checklist)
            tj = jobs.create({"kind": "setup", "email_job_id": ej["id"], "who": "Juan", "confirm": True,
                              "spec": {**spec, "name": spec["name"] + "_tag", "mailboxes": {"tag": "Main Batch"}}})["job"]
            tj = drain(tj["id"])
            self.assertEqual(tj["stage"], "waiting", tj["state"].get("error"))
            self.assertEqual(tj["state"]["account_ids"], [5])
            self.assertIn("Main Batch", tj["state"]["mailbox_note"])
            jobs.act({"id": sj["id"], "do": "build", "who": "Juan"})
            sj = drain(sj["id"])
        self.assertEqual(sj["status"], "done", sj["state"].get("error"))
        paths = [p for p, _ in sl.posts]
        self.assertEqual(paths[:6], ["/campaigns/create", "/campaigns/100/schedule", "/campaigns/100/settings", "/campaigns/100/sequences",
                                     "/campaigns/100/email-accounts", "/campaigns/create-subsequence"])
        self.assertNotIn("/campaigns/100/status", paths)       # never started: it stays a draft
        seq = dict(sl.posts)["/campaigns/100/sequences"]["sequences"]
        self.assertEqual([v["subject"] for v in seq[0]["seq_variants"]], ["{{Subject_A}}", "{{Subject_B}}"])
        self.assertIn("%sender-firstname%", seq[1]["email_body"])
        self.assertIn("blooio․com", seq[0]["seq_variants"][0]["email_body"])
        leads = dict(sl.posts)["/campaigns/100/leads"]["lead_list"]
        self.assertEqual(len(leads), 3)
        self.assertIn("%sender-firstname%", leads[0]["custom_fields"]["Email_A"])
        self.assertEqual(leads[0]["custom_fields"]["Source"], "aiark_us_net_new")
        self.assertFalse([c for c in sj["state"]["checks"] if c["status"] == "fail"], sj["state"]["checks"])
        self.assertEqual(sj["state"]["subsequence_id"], 101)

    def test_big_list_in_parts(self):
        """25,000 contacts: cut by headcount into exports of 10,000 or fewer, run all at once into one list."""
        per_size = {50: 6000, 150: 2000, 300: 7000, 450: 7000, 700: 5000}   # people per company headcount
        exports, people = [], {}

        def fake(method, url, body=None, headers=None, timeout=90):
            if url.endswith("/people"):
                r = body["account"]["employeeSize"]["range"][0]
                lo, hi = r["start"], r.get("end", 10**9)
                return 200, {"totalElements": sum(c for s, c in per_size.items() if lo <= s <= hi)}
            if url.endswith("/people/export"):
                exports.append(body)
                tid = f"t{len(exports)}"
                people[tid] = [person(100 * len(exports) + i, "P", "VP Marketing", f"p{len(exports)}_{i}@x{len(exports)}.com", "VALID") for i in range(2)]
                return 200, {"trackId": tid}
            if "/statistics" in url:
                tid = url.split("/export/")[1].split("/")[0]
                return 200, {"state": "DONE", "statistics": {"total": next(e["size"] for i, e in enumerate(exports) if f"t{i + 1}" == tid)}}
            if "/inquiries" in url:
                return 200, {"content": people[url.split("/export/")[1].split("/")[0]], "last": True}
            return self.tools(method, url, body, headers, timeout)
        s = store.save_search({"client": "Blooio", "campaign": "Big", "status": "approved", "created_by": "Juan",
                               "api_body": {"account": {"employeeSize": {"type": "RANGE", "range": [{"start": 11, "end": 1000}]}}},
                               "total": 27000, "spec": {}, "events": []})
        with mock.patch.object(listbuild, "http", fake):
            p = jobs.plan({"kind": "list", "search_id": s["id"], "n": 25000})["plan"]
            parts = p["slices"]
            self.assertTrue(all(x["count"] <= 10000 and x["n"] <= x["count"] for x in parts), parts)
            self.assertEqual(p["n"], 25000)
            self.assertEqual(sum(x["n"] for x in parts), 25000)
            # ranges never overlap and stay inside the search's own 11 to 1000
            rs = [(x["lo"], x["hi"]) for x in parts]
            self.assertTrue(all(a[1] < b[0] for a, b in zip(rs, rs[1:])), rs)
            self.assertTrue(rs[0][0] >= 11 and rs[-1][1] <= 1000, rs)
            # the 201-500 band (14,000) was halved
            self.assertIn((201, 350), rs)
            j = jobs.create({"kind": "list", "search_id": s["id"], "n": 25000, "who": "Juan", "confirm": True})["job"]
            self.assertEqual(len(j["parts"]), len(parts))
            j = drain(j["id"], 60)
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        self.assertEqual(len(exports), len(parts))                            # one paid export per part, no repeats
        self.assertTrue(all(e["size"] <= 10000 for e in exports))
        self.assertEqual(j["state"]["spend"]["aiark"], 25000)
        self.assertEqual(len(store.get_rows(j["id"], ["ready"])), 2 * len(parts))  # every part landed in the same list

    def test_parts_start_at_once_and_old_jobs_resume(self):
        """Every part's export starts in the first step; a job saved mid-export by the old one-at-a-time code resumes its
        running export (never paid twice) and starts the rest."""
        exports, ready = [], set()

        def fake(method, url, body=None, headers=None, timeout=90):
            if url.endswith("/people/export"):
                exports.append(body["size"])
                return 200, {"trackId": f"t{len(exports)}"}
            tid = url.split("/export/")[1].split("/")[0] if "/export/" in url else ""
            if "/statistics" in url:
                return 200, ({"state": "DONE", "statistics": {"total": 2}} if tid in ready else {"state": "PROCESSING"})
            if "/inquiries" in url:
                return 200, {"content": [person(hash(tid) % 1000 + i, "P", "VP Marketing", f"{tid}_{i}@x{tid}.com", "VALID") for i in range(2)], "last": True}
            return self.tools(method, url, body, headers, timeout)
        parts = [{"body": {"q": i}, "n": 2, "label": f"part {i}"} for i in range(3)]
        j = store.save_job({"kind": "list", "search_id": "s1", "client": "Blooio", "status": "running", "stage": "export", "created_by": "Juan",
                            "state": {"n": 6, "opts": {}, "api_body": {}, "segment": "x", "parts": [dict(p) for p in parts], "part": 0, "part_rows": 0,
                                      "spend": {}, "drops": {}, "notes": [], "page": 0, "rows": 0}})
        with mock.patch.object(listbuild, "http", fake):
            jobs.step({"id": j["id"]})
            self.assertEqual(len(exports), 3)                                   # all three started at once
            ready.update({"t1", "t2", "t3"})
            j = drain(j["id"], 20)
        self.assertEqual(j["status"], "done", j["state"].get("error"))
        self.assertEqual(len(exports), 3)
        # an old job: part 1 of 3 already downloaded, part 2 exporting with its track id in the top level state
        exports.clear(); ready.clear()
        old = store.save_job({"kind": "list", "search_id": "s2", "client": "Blooio", "status": "running", "stage": "export_wait", "created_by": "Juan",
                              "state": {"n": 6, "opts": {}, "api_body": {}, "segment": "x", "parts": [dict(p) for p in parts], "part": 1, "part_rows": 0,
                                        "track_id": "old2", "next_check": 0, "spend": {"aiark": 2}, "drops": {}, "notes": [], "page": 0, "rows": 2}})
        store.add_rows(old["id"], [{"aiark_id": "a1", "first": "A", "email": "a@old.com"}, {"aiark_id": "a2", "first": "B", "email": "b@old.com"}], 0, "raw")
        with mock.patch.object(listbuild, "http", fake):
            jobs.step({"id": old["id"]})
            self.assertEqual(len(exports), 1)                                   # only part 3 is new: part 2 keeps its export
            ready.update({"old2", "t1"})
            old = drain(old["id"], 20)
        self.assertEqual(old["status"], "done", old["state"].get("error"))
        self.assertEqual(old["state"]["spend"]["aiark"], 6)

    def test_limits(self):
        with self.assertRaises(listbuild.JobError):
            listbuild.plan({"total": 90000}, 60000)
        p = listbuild.plan({"total": 50000}, 10000)
        self.assertEqual(p["aiark_credits"], 10000)
        self.assertIsNone(p["slices"])
        self.assertEqual(p["expected_deliverable"], 4000)
        # a single headcount with more than 10,000 people can't be cut further
        with mock.patch.object(listbuild, "count", lambda b: 20000):
            with self.assertRaises(listbuild.JobError):
                listbuild.split({"account": {"employeeSize": {"type": "RANGE", "range": [{"start": 7, "end": 7}]}}}, 15000)
        # a huge search only needs its bands counted when the share of each fits one export
        with mock.patch.object(listbuild, "count", lambda b: 30000):
            parts, covered = listbuild.split({}, 40000)
        self.assertEqual(covered, 30000 * len(listbuild.SIZE_BANDS))
        self.assertEqual(sum(p["n"] for p in parts), 40000)
        self.assertTrue(all(p["n"] <= 10000 for p in parts))
        self.assertEqual(listbuild.allocate([{"count": 3}, {"count": 1}], 2), [{"count": 3, "n": 2}])
        with self.assertRaises(smartsetup.SetupError):
            smartsetup.validate({"type": "ColdOutreach", "name": "Blooio_x", "schedule": {"max_new_leads_per_day": 100}, "mailboxes": {}, "subsequence": {}})

    def test_subsequence_from_template(self):
        """The goal subsequence comes from the client's TYPE_ DEFAULT CAMPAIGN TEMPLATE first, else the newest <type>_ one."""
        camps = [{"id": 1, "name": "TYPE_ DEFAULT CAMPAIGN TEMPLATE"}, {"id": 2, "name": "No Show/Cancelled", "parent_campaign_id": 1},
                 {"id": 3, "name": "TYPE_SUBSEQUENCE", "parent_campaign_id": 1}, {"id": 4, "name": "Subsequence", "parent_campaign_id": 1},
                 {"id": 9, "name": "ColdOutreach_Live"}, {"id": 10, "name": "ColdOutreach_Subsequence", "parent_campaign_id": 9}]

        class SL:
            def __init__(self, c): self.c = c
            def get(self, path, params=None): return self.c
        self.assertEqual(smartsetup.find_subsequence(SL(camps), "ColdOutreach")["id"], 3)
        tpl_typed = camps + [{"id": 5, "name": "ColdOutreach_Subsequence", "parent_campaign_id": 1}]
        self.assertEqual(smartsetup.find_subsequence(SL(tpl_typed), "ColdOutreach")["id"], 5)   # the template's own typed one wins
        self.assertEqual(smartsetup.find_subsequence(SL(camps[4:]), "ColdOutreach")["id"], 10)   # no template: the newest live one
        self.assertIsNone(smartsetup.find_subsequence(SL(camps[4:]), "Podcast"))

    def test_signature_from_sop_and_context(self):
        """No signature typed: the SOP closers, and the sender title and website read from the approved client context."""
        import targeting
        accts = [{"id": 1, "from_name": "Christian Denuble", "tags": [{"tag_name": "Main Batch"}]},
                 {"id": 2, "from_name": "Other Person", "tags": [{"tag_name": "InboxKit"}]}]

        class SL:
            def get(self, path, params=None): return accts if params["offset"] == 0 else []
        self.assertEqual(smartsetup.senders(SL(), "Main Batch"), ["Christian Denuble"])
        ctx = {"status": "approved", "context_md": "## Company\nContact: Manuel. Website: clear-tech.com.\n- Christian, co-founder and CTIO."}
        asked = []

        def ask(client, names, md):
            asked.append(names)
            return {"website": "https://www.clear-tech.com/", "titles": ["Co-Founder", "CTIO"], "sender": "Christian Denuble",
                    "evidence": "Christian (co-founder, CTIO)"}
        with mock.patch.object(targeting, "context", lambda c: ctx), mock.patch.object(smartsetup, "_ask_signature", ask):
            sig = smartsetup.signature_defaults("Clear-Tech", SL())
            again = smartsetup.signature_defaults("Clear-Tech", SL())          # saved: no second Claude call
        self.assertEqual(asked, [["Christian Denuble"]])
        self.assertEqual((sig["website"], sig["titles"], sig["closers"]), ("clear-tech.com", ["Co-Founder", "CTIO"], smartsetup.SOP_CLOSERS))
        self.assertEqual(again["titles"], ["Co-Founder", "CTIO"])
        html_ = smartsetup.signature_html(sig)
        self.assertIn("{Co-Founder|CTIO}", html_)
        self.assertIn("{Appreciate it|Best|Regards|Cheers|Thanks|Take care}", html_)
        self.assertNotIn("clear-tech.com", html_)                              # the dot is replaced so it isn't a link
        with mock.patch.object(targeting, "context", lambda c: None):
            self.assertIn("Approve the client context", smartsetup.signature_defaults("Nobody", SL())["note"])

    def test_no_regular_dot_in_any_email(self):
        """Every domain in every email uses the one dot leader, never a real dot, so Smartlead never sends a link."""
        dot = emailrun.NO_LINK_DOT
        out = emailrun.no_links("See https://www.clear-tech.com/x or clear-tech.com. 29.5x faster, e.g. 3.5 days. {{first_name}}")
        self.assertEqual(out, f"See clear-tech{dot}com/x or clear-tech{dot}com. 29.5x faster, e.g. 3.5 days. {{{{first_name}}}}")
        self.assertIn(f"acme{dot}io", emailrun.body_html("Look at acme.io"))
        self.assertIn(f"calendly{dot}com", smartsetup.text_html("Book at calendly.com/x"))
        self.assertIn(f"clear-tech{dot}com", smartsetup.signature_html({"closers": ["Thanks"], "titles": ["CTIO"], "website": "www.clear-tech.com"}))
        self.assertEqual(smartsetup._html_no_links('<div style="a.b">acme.io</div>'), f'<div style="a.b">acme{dot}io</div>')
        self.assertTrue(smartsetup.LINK_RE.search("<div>see acme.com</div>"))   # the checklist fails a domain with a real dot
        self.assertFalse(smartsetup.LINK_RE.search(f"<div>see acme{dot}com, 3.5 days</div>"))

    def test_followups_never_carry_the_full_signature(self):
        """SOP: a follow up ends with its last line, then "- %sender-firstname%". Never closers, title and website."""
        sig = {"closers": ["Thanks"], "titles": ["CTIO"], "website": "clear-tech.com"}
        copy = {"variants": [{"id": "A", "subject": "s"}], "followups": [
            {"delay_days": 3, "body": "Did this land?\n\nWorth a chat?\n\n{{sender_first_name}}"},
            {"delay_days": 4, "body": "Last one from me.\n- %sender-firstname%"}]}
        steps = smartsetup.sequence_steps(copy, sig, "rotate")
        self.assertIn("clear-tech", steps[0]["variants"][0]["bodyHtml"])          # Email 1: the full signature
        for s in steps[1:]:
            b = s["variants"][0]["bodyHtml"]
            self.assertTrue(b.endswith("<div>- %sender-firstname%</div>"), b)
            self.assertEqual(b.count("%sender"), 1)
            self.assertNotIn("clear-tech", b)
            self.assertNotIn("CTIO", b)
            self.assertNotIn("{{sender_first_name}}", b)
        checks = {c["check"]: c["status"] for c in smartsetup.checklist({"type": "ColdOutreach", "subsequence": {"mode": "none"}}, "ColdOutreach_x",
                                                                         {}, {}, steps, [], [], None)}
        self.assertEqual(checks["Follow-ups end with '- sender name', not the full signature (SOP)"], "pass")
        bad = [steps[0], {"delayDays": 3, "variants": [{"label": "A", "subject": "", "bodyHtml": "<div>Hi</div><br>" + smartsetup.signature_html(sig)}]}]
        checks = {c["check"]: c["status"] for c in smartsetup.checklist({"type": "ColdOutreach", "subsequence": {"mode": "none"}}, "ColdOutreach_x",
                                                                         {}, {}, bad, [], [], None)}
        self.assertEqual(checks["Follow-ups end with '- sender name', not the full signature (SOP)"], "fail")

    def test_update_followups_in_a_built_draft(self):
        """A draft built with the old follow-ups: rewrite them in place, step 1 and its variants sent back as they were."""
        full_sig = "<div>Thanks,</div><div>%sender-firstname%</div><div>CTIO</div><div>clear-tech․com</div>"
        live = [{"id": 11, "seq_number": 1, "seq_delay_details": {"delay_in_days": 1},
                 "sequence_variants": [{"id": 1, "variant_label": "A", "subject": "{{Subject_A}}", "email_body": "{{Email_A}}<br>" + full_sig},
                                       {"id": 2, "variant_label": "B", "subject": "{{Subject_B}}", "email_body": "{{Email_B}}<br>" + full_sig}]},
                {"id": 12, "seq_number": 2, "seq_delay_details": {"delayInDays": 3}, "email_body": "<div>Old follow up</div><br>" + full_sig}]
        posts = []

        class SL:
            def get(self, path, params=None):
                if path.endswith("/sequences"):
                    return live if "/100/" in path else []
                if path.endswith("/email-accounts"):
                    return [{"id": 5, "is_smtp_success": True, "is_imap_success": True}]
                return {"status": "DRAFTED", "name": "ColdOutreach_x"} if path == "/campaigns/100" else {}

            def post(self, path, body):
                posts.append((path, body)); return {"ok": True}
        job = {"id": "j1", "client": "Clear-Tech", "state": {"campaign_id": 100, "mode": "all", "email_job_id": "none",
               "copy": {"variants": [{"id": "A", "subject": "s"}, {"id": "B", "subject": "s"}], "followups": [{"delay_days": 3, "body": "New follow up\n\n{{sender_first_name}}"}]},
               "spec": {"type": "ColdOutreach", "name": "ColdOutreach_x", "source": "s", "subsequence": {"mode": "none"},
                        "signature": {"closers": ["Thanks"], "titles": ["CTIO"], "website": "clear-tech.com"}}}}
        with mock.patch.object(smartsetup, "SL_FOR", lambda c: SL()), mock.patch.object(smartsetup, "_leads", lambda j: ([], {})):
            self.assertEqual(smartsetup.update_followups(job), [2])
        path, body = posts[0]
        self.assertEqual(path, "/campaigns/100/sequences")
        s1, s2 = body["sequences"]
        self.assertEqual((s1["id"], [v["id"] for v in s1["seq_variants"]]), (11, [1, 2]))       # step 1 untouched
        self.assertEqual(s1["seq_variants"][0]["email_body"], "{{Email_A}}<br>" + full_sig)
        self.assertEqual((s2["id"], s2["seq_delay_details"]["delay_in_days"]), (12, 3))
        self.assertEqual(s2["email_body"], "<div>New follow up</div><div>- %sender-firstname%</div>")
        self.assertNotIn("status", path)                                                       # never started

    def test_mailboxes_by_tag(self):
        """Mailboxes default to the client's Smartlead accounts tagged Main Batch; disconnected ones are left out."""
        main, other = {"tag_id": 1, "tag_name": "Main Batch"}, {"tag_id": 2, "tag_name": "InboxKit"}
        accts = [{"id": i, "from_email": f"m{i}@x.com", "tags": [main, other] if i % 2 else [other], "is_smtp_success": i != 7,
                  "is_imap_success": True} for i in range(1, 151)]

        class SL:
            def get(self, path, params=None):
                assert path == "/email-accounts/", path
                return accts[params["offset"]:params["offset"] + params["limit"]]
        ids, note = smartsetup.tagged_accounts(SL(), "main batch")
        self.assertEqual(len(ids), 74)                                     # 75 tagged across two pages, one disconnected
        self.assertNotIn(7, ids)
        self.assertIn("left out 1", note)
        with self.assertRaisesRegex(smartsetup.SetupError, "No connected mailbox"):
            smartsetup.tagged_accounts(SL(), "Nope")
        smartsetup.validate({"type": "ColdOutreach", "name": "ColdOutreach_x", "source": "s", "mailboxes": {"tag": "Main Batch"}, "subsequence": {}})


if __name__ == "__main__":
    unittest.main()
