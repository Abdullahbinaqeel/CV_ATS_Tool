"""Run: python -m unittest discover -s tests -v"""
import tempfile
import time
import unittest
from pathlib import Path

from cvt import scout
from cvt.store import Store

PREFS = {**scout.DEFAULTS["prefs"], "title_keywords": ["AI", "ML", "LLM", "Backend"],
         "exclude_title_words": scout.SENIOR_WORDS, "locations": ["Pakistan", "Remote"], "years_experience": 1.6,
         "avoid_keywords": ["security clearance"]}


class Canonical(unittest.TestCase):
    def test_linkedin_variants_same_key(self):
        a = scout.canonical("https://www.linkedin.com/jobs/view/senior-ai-engineer-at-acme-4012345678/?trk=x")
        b = scout.canonical("https://www.linkedin.com/jobs/search/?currentJobId=4012345678&keywords=ai")
        c = scout.canonical("https://pk.linkedin.com/jobs/view/4012345678")
        self.assertEqual(a[0], "linkedin:4012345678")
        self.assertEqual(a[0], b[0]); self.assertEqual(a[0], c[0])
        self.assertEqual(a[2], "https://www.linkedin.com/jobs/view/4012345678/")

    def test_indeed(self):
        k, s, u = scout.canonical("https://pk.indeed.com/jobs?q=ai&vjk=abc123def")
        self.assertEqual((k, s, u), ("indeed:abc123def", "indeed", "https://pk.indeed.com/viewjob?jk=abc123def"))

    def test_rozee(self):
        k, s, _ = scout.canonical("https://www.rozee.pk/acme-ai-engineer-lahore-jobs-1495233?ref=x")
        self.assertEqual((k, s), ("rozee:1495233", "rozee"))

    def test_generic(self):
        self.assertEqual(scout.canonical("https://jobs.lever.co/acme/1234-abcd/#x")[0], "web:jobs.lever.co/acme/1234-abcd")


class Parsing(unittest.TestCase):
    def test_age(self):
        self.assertEqual(scout.parse_age_days("Just posted"), 0)
        self.assertEqual(scout.parse_age_days("3 days ago"), 3)
        self.assertEqual(scout.parse_age_days("Reposted 2 weeks ago"), 14)
        self.assertAlmostEqual(scout.parse_age_days("5 hours ago"), 5 / 24)
        self.assertEqual(scout.parse_age_days("30+ days ago"), 30)
        self.assertIsNone(scout.parse_age_days("whenever"))

    def test_applicants(self):
        self.assertEqual(scout.parse_applicants("Over 200 applicants"), 200)
        self.assertEqual(scout.parse_applicants("Be among the first 25 applicants"), 12)
        self.assertIsNone(scout.parse_applicants(""))

    def test_years(self):
        self.assertEqual(scout.years_required("You have 5+ years of professional experience with Python."), 5)
        self.assertEqual(scout.years_required("1-3 years of experience in React; 2 years experience with AWS"), 2)
        self.assertEqual(scout.years_required("Minimum 3 yrs exp"), 3)
        self.assertIsNone(scout.years_required("Founded 20 years ago, we build software."))
        self.assertIsNone(scout.years_required("No experience needed"))

    def test_mode(self):
        self.assertEqual(scout.detect_mode({"title": "AI Engineer (Remote)"}), "remote")
        self.assertEqual(scout.detect_mode({"location": "Lahore (Hybrid)"}), "hybrid")
        self.assertEqual(scout.detect_mode({"text": "This is an on-site role in Karachi."}), "onsite")
        self.assertEqual(scout.detect_mode({"text": "Great team."}), "unknown")


class Rules(unittest.TestCase):
    def job(self, **kw):
        return {"title": "AI Engineer", "company": "Acme", "location": "Lahore, Pakistan", "text": "Build LLM apps.", **kw}

    def test_keeps_good_job(self):
        self.assertIsNone(scout.rule_filter(self.job(), PREFS))

    def test_senior_title(self):
        self.assertIn("Senior", scout.rule_filter(self.job(title="Senior AI Engineer"), PREFS))

    def test_sr_dot(self):
        self.assertIn("Sr", scout.rule_filter(self.job(title="Sr. ML Engineer"), PREFS))

    def test_title_keywords(self):
        self.assertIn("target keywords", scout.rule_filter(self.job(title="Sales Executive"), PREFS))

    def test_title_keywords_do_not_hide_close_titles(self):
        p = {**PREFS, "title_keywords": ["AI Engineer", "Full Stack", "AI Agents"]}
        for t in ["AI Agent Engineer", "Applied AI Engineer", "Full-Stack Developer", "Engineer, AI Platform", "AI Agent Developer"]:
            self.assertIsNone(scout.rule_filter(self.job(title=t), p), t)
        for t in ["Sales Engineer", "AI Sales Executive", "Stack Overflow Moderator"]:
            self.assertIn("target keywords", scout.rule_filter(self.job(title=t), p), t)

    def test_years(self):
        r = scout.rule_filter(self.job(text="Requires 5+ years of experience building APIs."), PREFS)
        self.assertIn("5+ years", r)
        self.assertIsNone(scout.rule_filter(self.job(text="2+ years of experience with Python"), PREFS))

    def test_location(self):
        self.assertIn("not in your list", scout.rule_filter(self.job(location="Berlin, Germany", text="On-site in Berlin."), PREFS))
        self.assertIsNone(scout.rule_filter(self.job(location="Berlin, Germany", text="This role is fully remote."), PREFS))

    def test_blocklist_and_avoid(self):
        p = {**PREFS, "blocklist_companies": ["acme"]}
        self.assertIn("blocklist", scout.rule_filter(self.job(), p))
        self.assertIn("clearance", scout.rule_filter(self.job(text="Active security clearance required"), PREFS))

    def test_generic_defaults_filter_nothing_personal(self):
        d = scout.DEFAULTS["prefs"]
        job = self.job(title="Senior Accountant", location="Berlin", text="Needs 8+ years of experience.")
        self.assertIsNone(scout.rule_filter(job, d))          # a new user's defaults don't hide jobs

    def test_old_job(self):
        self.assertIn("Posted", scout.rule_filter(self.job(posted_days=40, seen_at=time.time()), PREFS))


class Priority(unittest.TestCase):
    def test_order(self):
        fresh = scout.priority({"fit": 80, "posted_days": 0.5, "seen_at": time.time(), "applicants": 10, "easy_apply": 1})
        old = scout.priority({"fit": 80, "posted_days": 10, "seen_at": time.time(), "applicants": 300})
        self.assertEqual(fresh, 80.0)
        self.assertLess(old, fresh)


class StoreAndIngest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.store = Store(d / "t.db")

        class P:
            summary_md = staticmethod(lambda: "")
            version = staticmethod(lambda: "")
        self.sc = scout.Scout(self.store, scout.Settings(d / "s.json"), P(), lambda: "", d / "w")

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_dedupe_and_states(self):
        r = self.sc.ingest([{"url": "https://www.linkedin.com/jobs/view/123456789/", "title": "AI Engineer"},
                            {"url": "https://www.linkedin.com/jobs/search/?currentJobId=123456789"},
                            {"url": "https://pk.indeed.com/viewjob?jk=aa11", "title": "ML Engineer"}])
        self.assertEqual((r["added"], r["known"]), (2, 1))
        self.assertEqual([n["url"] for n in r["need_page"]], ["https://pk.indeed.com/viewjob?jk=aa11"])
        # the page text arrives later -> queued
        self.sc.page({"url": "https://pk.indeed.com/viewjob?jk=aa11", "text": "x" * 300})
        self.assertEqual(self.store.by_key("indeed:aa11")["state"], "queued")
        self.assertEqual(self.store.claim()["key"], "linkedin:123456789")

    def test_unreadable_pages_keep_a_clear_reason(self):
        urls = ["https://careers.acme.com/jobs/1", "https://www.rozee.pk/acme-ai-engineer-lahore-jobs-1234567",
                "https://careers.acme.com/jobs/2"]
        self.sc.ingest([{"url": u, "title": "AI Engineer"} for u in urls])
        self.sc.page({"url": urls[0], "text": "", "no_access": True})
        self.sc.page({"url": urls[1], "text": "", "blocked": True})
        self.sc.page({"url": urls[2], "text": "short"})
        a, b, c = (self.store.by_key(scout.canonical(u)[0]) for u in urls)
        self.assertEqual(a["state"], "needs_page")
        self.assertIn("not allowed to read careers.acme.com", a["error"])
        self.assertEqual(b["state"], "needs_page")
        self.assertIn("bot check", b["error"])
        self.assertEqual(c["state"], "error")

    def test_reevaluate_without_ai(self):
        sc, st = self.sc, self.store
        a = st.insert(key="web:a", source="web", url="https://a", title="AI Engineer", company="A", location="Remote",
                      text="Build agents. 2+ years of experience.", state="shortlisted", fit=75, screen="{}")
        b = st.insert(key="web:b", source="web", url="https://b", title="Senior AI Engineer", company="B", location="Remote",
                      text="Lead things.", state="filtered", reason="Title has 'Senior'")
        sc.settings.patch({"prefs": {"threshold": 80}})
        r = sc.reevaluate()
        self.assertEqual(st.get(a)["state"], "low_fit")      # threshold raised -> moved out of the inbox, no AI call
        self.assertEqual(st.get(b)["state"], "queued")       # no longer filtered -> goes to the AI queue
        self.assertEqual((r["low_fit"], r["queued"]), (1, 1))
        st.update(b, state="low_fit", fit=50, screen="{}")       # screened meanwhile
        sc.settings.patch({"prefs": {"exclude_title_words": ["Senior"]}})
        sc.reevaluate()
        self.assertEqual(st.get(b)["state"], "filtered")      # filter added back -> filtered at once

    def test_requeue_on_profile_change(self):
        st = self.store
        a = st.insert(key="web:c", source="web", url="https://c", title="AI", text="x", state="shortlisted", fit=90)
        t = st.insert(key="web:d", source="web", url="https://d", title="AI", text="x", state="tailored", fit=90)
        self.assertEqual(self.sc.requeue_active("test"), 1)
        self.assertEqual(st.get(a)["state"], "queued")
        self.assertEqual(st.get(t)["state"], "tailored")     # tailored / applied jobs are left alone

    def test_settings_patch_types(self):
        s = self.sc.settings.patch({"prefs": {"threshold": "75", "locations": "Lahore, Remote", "bogus": 1},
                                    "scan": {"passive": 0}})
        self.assertEqual(s["prefs"]["threshold"], 75)
        self.assertEqual(s["prefs"]["locations"], ["Lahore", "Remote"])
        self.assertFalse(s["scan"]["passive"])
        self.assertNotIn("bogus", s["prefs"])


if __name__ == "__main__":
    unittest.main()
