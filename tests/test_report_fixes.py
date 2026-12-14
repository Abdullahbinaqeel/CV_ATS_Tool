import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("CV_TAILOR_NO_BROWSER", "1")
import app  # noqa: E402
from cvt import scoring  # noqa: E402


class TitleKeyword(unittest.TestCase):
    def test_job_title_is_not_a_keyword(self):
        kws = [{"term": "AI Agent Engineer"}, {"term": "Senior AI Agent Engineer"}, {"term": "LangChain"}]
        self.assertEqual([k["term"] for k in scoring.drop_title_keywords(kws, "AI Agent Engineer")], ["LangChain"])

    def test_one_missing_keyword_says_it(self):
        last = scoring.ats_check("word " * 400, keywords=[{"term": "X", "importance": "high", "status": "missing"}])[-1]
        self.assertIn("1 important keyword not", last["title"])
        self.assertIn("Add it only", last["detail"])


class Pins(unittest.TestCase):
    def setUp(self):
        self.old, self.tmp = app.PINS, tempfile.TemporaryDirectory()
        app.PINS = Path(self.tmp.name)

    def tearDown(self):
        app.PINS = self.old
        self.tmp.cleanup()

    def test_second_run_reuses_first_runs_lists(self):
        url = "https://www.linkedin.com/jobs/view/4500247910/"
        kws = [{"term": "Python", "variants": [], "category": "tool", "importance": "high", "note": "a"}]
        reqs = [{"requirement": "Python", "kind": "required", "status": "met", "evidence": "x"}]
        app.save_pin("job text v1", "cv", "prof", kws, reqs, url)
        pin = app.load_pin("job text v2 (applicant count changed)", "cv", "prof", url + "?trk=x")
        data = {"keywords": [{"term": "Docker", "note": "b"}], "requirements": [{"requirement": "Other", "status": "unmet"}]}
        app.apply_pin(data, pin)
        self.assertEqual([k["term"] for k in data["keywords"]], ["Python"])
        self.assertEqual(data["requirements"][0]["status"], "met")
        self.assertIsNone(app.load_pin("job", "other cv", "prof", url)["requirements"])


class JobKey(unittest.TestCase):
    def test_linkedin_forms_match(self):
        a = app.job_key({"jd_url": "https://www.linkedin.com/jobs/view/4500247910/"})
        b = app.job_key({"jd_url": "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4500247910"})
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()


class StatusPerJob(unittest.TestCase):
    def test_status_on_old_version_applies_to_job(self):
        import json
        with tempfile.TemporaryDirectory() as t:
            old, app.APPS = app.APPS, Path(t)
            try:
                url = "https://www.linkedin.com/jobs/view/4500247910/"
                for name, created in (("v1", "2026-12-13 04:43"), ("v2", "2026-12-14 07:41")):
                    (Path(t) / name).mkdir()
                    (Path(t) / name / "application.json").write_text(json.dumps(
                        {"run_id": name, "jd_url": url, "created": created, "status": "not_applied"}), encoding="utf-8")
                sent = {}
                fake = type("H", (), {"send_json": lambda self, o, c=200: sent.update(o)})()
                app.Handler.run_status(fake, {"folder": "v1", "status": "applied"})
                rows = app.list_runs()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["status"], "applied")
                self.assertEqual(rows[0]["versions"][0]["status"], "applied")
            finally:
                app.APPS = old


class ProfileJob(unittest.TestCase):
    def test_running_update_is_reported(self):
        app.set_job("pj1", status="running", step="Reading GitHub...")
        app.PROFILE_JOB["id"] = "pj1"
        self.assertEqual(app.profile_job()["step"], "Reading GitHub...")
        app.set_job("pj1", status="done")
        self.assertIsNone(app.profile_job())
        app.PROFILE_JOB["id"] = None
