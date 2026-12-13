"""Job Scout: settings, job intake, 3-stage screening and the inbox.

Stage 1  rule filter (code, free)        -> filtered (with the reason) / duplicate
Stage 2  fast AI screen (Groq by default) -> fit computed by scoring.job_fit
Stage 3  deep check (Claude by default)   -> only for jobs with fit >= deep_min
Result:  shortlisted (fit >= threshold) or low_fit. Everything keeps its reason so you can check the filters.
"""
import copy
import hashlib
import json
import random
import re
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import engine, scoring
from .jobfetch import fetch_job

DEFAULTS = {
    # Generic defaults for a new user; the setup wizard fills these in (saved to data/settings.json).
    "prefs": {
        "title_keywords": [],          # empty = any title
        "exclude_title_words": [],     # e.g. Senior, Lead (suggested by the wizard from your years)
        "locations": [],               # empty = anywhere
        "work_modes": ["remote", "hybrid", "onsite"],
        "years_experience": 0.0,       # 0 = not set (the years rule is skipped)
        "years_slack": 1.5,
        "max_age_days": 21,
        "threshold": 70,
        "deep_min": 60,
        "blocklist_companies": [],
        "avoid_keywords": [],
        "visa_note": "",
    },
    "engines": {"screen": "groq", "deep": "", "tailor": ""},
    "scan": {"max_per_scan": 40, "delay_min": 4, "delay_max": 9, "passive": True, "deep_check": True,
             "paused": False, "workers": 2},
    "setup": {"done": False, "mode": "", "tour_done": False},   # mode: "manual" (tailoring only) or "scout" (with the extension)
}
SENIOR_WORDS = ["Senior", "Sr", "Lead", "Principal", "Staff", "Head", "Director", "Manager", "Architect", "VP"]

WORK_MODES = ("remote", "hybrid", "onsite")


# --------------------------------------------------------------------------- settings

class Settings:
    def __init__(self, path: Path):
        self.path, self.lock = path, threading.Lock()

    def rev(self) -> int:
        """Changes whenever the settings file changes (app and extension poll it to stay in sync)."""
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return 0

    def get(self) -> dict:
        out = copy.deepcopy(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            saved = {}
        for sec, vals in saved.items():
            if isinstance(vals, dict) and sec in out:
                out[sec].update(vals)
        return out

    def patch(self, patch: dict) -> dict:
        with self.lock:
            cur = self.get()
            for sec, vals in (patch or {}).items():
                if sec not in DEFAULTS or not isinstance(vals, dict):
                    continue
                for k, v in vals.items():
                    if k not in DEFAULTS[sec]:
                        continue
                    d = DEFAULTS[sec][k]
                    if isinstance(d, bool):
                        v = bool(v)
                    elif isinstance(d, (int, float)):
                        v = float(v) if isinstance(d, float) else int(float(v))
                    elif isinstance(d, list):
                        v = [x.strip() for x in (v.split(",") if isinstance(v, str) else v) if str(x).strip()]
                    else:
                        v = str(v).strip()
                    cur[sec][k] = v
            self.path.write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")
            return cur


# --------------------------------------------------------------------------- parsing helpers

def canonical(url: str):
    """(key, source, clean_url) - one id per job however the link looks."""
    url = (url or "").strip()
    u = urlparse(url)
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    qs = parse_qs(u.query)
    if "linkedin.com" in host:
        m = (re.search(r"currentJobId=(\d+)", url) or re.search(r"/jobs/view/(?:[^/?#]*?-)?(\d{6,})", u.path)
             or re.search(r"jobPosting/(\d{6,})", u.path))
        if m:
            return f"linkedin:{m.group(1)}", "linkedin", f"https://www.linkedin.com/jobs/view/{m.group(1)}/"
    if "indeed." in host:
        jk = (qs.get("jk") or qs.get("vjk") or [""])[0]
        if jk:
            return f"indeed:{jk}", "indeed", f"https://{u.netloc}/viewjob?jk={jk}"
    if host.endswith("rozee.pk"):
        m = re.search(r"-(\d{5,})(?:/|$)", u.path) or re.search(r"/(\d{5,})(?:/|$)", u.path)
        if m:
            return f"rozee:{m.group(1)}", "rozee", f"https://{u.netloc}{u.path}".rstrip("/")
    path = u.path.rstrip("/")
    return f"web:{host}{path.lower()}", host or "web", f"{u.scheme or 'https'}://{u.netloc}{path}"


def parse_age_days(label) -> float | None:
    """'3 days ago', 'Posted 2 hours ago', 'Just posted', '30+ days ago', '1 week ago', ISO date."""
    if label is None or label == "":
        return None
    s = str(label).strip().lower()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return max(0.0, (time.time() - time.mktime(time.strptime(m.group(0), "%Y-%m-%d"))) / 86400)
        except Exception:
            return None
    if re.search(r"just|today|now|moments?|few seconds", s):
        return 0.0
    if "yesterday" in s:
        return 1.0
    m = re.search(r"(\d+)\s*\+?\s*(minute|min|hour|hr|day|week|wk|month|mo|year)", s)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    mult = {"minute": 1 / 1440, "min": 1 / 1440, "hour": 1 / 24, "hr": 1 / 24, "day": 1, "week": 7, "wk": 7,
            "month": 30, "mo": 30, "year": 365}[unit]
    return n * mult


def parse_applicants(label) -> int | None:
    if label is None or label == "":
        return None
    if isinstance(label, (int, float)):
        return int(label)
    s = str(label).lower().replace(",", "")
    m = re.search(r"(\d+)", s)
    if not m:
        return None
    n = int(m.group(1))
    if "among the first" in s or "be an early" in s:
        return max(1, n // 2)
    return n


YEARS_RE = re.compile(
    r"(?<![\d.])(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*(?:years?|yrs?)\b(?:'|’)?"
    r"(?:\s+of)?[^.\n;]{0,60}?\b(?:experience|exp)\b", re.I)


def years_required(text: str) -> int | None:
    vals = [int(m.group(1)) for m in YEARS_RE.finditer(text or "") if 0 < int(m.group(1)) <= 15]
    return max(vals) if vals else None


def detect_mode(job: dict) -> str:
    head = " ".join(str(job.get(k) or "") for k in ("title", "location", "work_mode")).lower()
    text = (job.get("text") or "")[:4000].lower()
    if re.search(r"\bhybrid\b", head):
        return "hybrid"
    if re.search(r"\bremote\b", head) or re.search(r"(fully|100%|completely)\s+remote|remote[- ](first|only)|work from home|wfh", text):
        return "remote"
    if re.search(r"\b(on-?site|in-?office)\b", head):
        return "onsite"
    if re.search(r"\bhybrid\b", text):
        return "hybrid"
    if re.search(r"\b(on-?site|in-?office|onsite)\b", text):
        return "onsite"
    return "unknown"


def _word(term: str, text: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(term.lower()) + r"(?![A-Za-z0-9])", (text or "").lower()))


def _title_has(kw: str, title: str) -> bool:
    """Title keyword match that does not hide good jobs: 'AI Engineer' also matches 'AI Agent Engineer',
    'Full Stack' matches 'Full-Stack', 'AI Agents' matches 'AI Agent Developer'."""
    t = re.sub(r"[-/_|,()]+", " ", title or "")
    k = re.sub(r"[-/_|,()]+", " ", kw or "").strip()
    if not k:
        return False
    if _word(k, t):
        return True
    words = k.split()
    def one(w):
        return _word(w, t) or (len(w) > 3 and w.lower().endswith("s") and _word(w[:-1], t))
    return len(words) > 1 and all(one(w) for w in words)


def norm_key(*parts) -> str:
    return re.sub(r"[^a-z0-9]+", " ", " ".join(p or "" for p in parts).lower()).strip()


def text_hash(text: str) -> str:
    return hashlib.sha1(norm_key((text or "")[:3000]).encode()).hexdigest()


def rule_filter(job: dict, prefs: dict) -> str | None:
    """Stage 1. Returns the reason a job is filtered out, or None to keep it."""
    title, company, text = job.get("title") or "", job.get("company") or "", job.get("text") or ""
    for c in prefs.get("blocklist_companies") or []:
        if c and c.lower() in company.lower():
            return f"Company on your blocklist ({c})"
    for w in prefs.get("exclude_title_words") or []:
        if w and _word(w, title):
            return f"Title has '{w}' (excluded seniority)"
    kws = prefs.get("title_keywords") or []
    if kws and title and not any(_title_has(k, title) for k in kws):
        return "Title doesn't match your target keywords"
    for w in prefs.get("avoid_keywords") or []:
        if w and w.lower() in text.lower():
            return f"Mentions '{w}'"
    yrs = years_required(text)
    mine = float(prefs.get("years_experience") or 0)
    if mine > 0 and yrs is not None and yrs > mine + float(prefs.get("years_slack") or 0):
        return f"Asks for {yrs}+ years of experience (you have ~{mine:g})"
    age = current_age(job)
    if age is not None and prefs.get("max_age_days") and age > float(prefs["max_age_days"]):
        return f"Posted {int(age)} days ago (older than {prefs['max_age_days']})"
    mode = job.get("work_mode") or detect_mode(job)
    modes = prefs.get("work_modes") or list(WORK_MODES)
    if mode in WORK_MODES and mode not in modes:
        return f"{mode.capitalize()} job (you want {', '.join(modes)})"
    locs = [l for l in prefs.get("locations") or [] if l.lower() != "remote"]
    loc = job.get("location") or ""
    if locs and loc and mode != "remote" and not any(l.lower() in loc.lower() for l in locs):
        if not ("remote" in [l.lower() for l in prefs.get("locations") or []] and _word("remote", loc)):
            return f"Location '{loc}' is not in your list"
    return None


def current_age(job: dict) -> float | None:
    if job.get("posted_days") is None:
        return None
    return float(job["posted_days"]) + max(0.0, time.time() - float(job.get("seen_at") or time.time())) / 86400


def priority(job: dict) -> float:
    """fit x freshness x competition x effort (0-100). Applying early matters a lot."""
    fit = float(job.get("fit") or 0)
    age = current_age(job)
    fresh = 0.8 if age is None else 1.0 if age < 1 else 0.85 if age < 3 else 0.6 if age < 7 else 0.4
    n = job.get("applicants")
    comp = 0.8 if n is None else 1.0 if n < 25 else 0.85 if n < 100 else 0.65
    effort = 1.0 if job.get("easy_apply") else 0.9
    return round(fit * fresh * comp * effort, 1)


# --------------------------------------------------------------------------- pipeline

class Scout:
    def __init__(self, store, settings: Settings, profile, cv_text_fn, workdir: Path, log=print):
        self.store, self.settings, self.profile, self.cv_text = store, settings, profile, cv_text_fn
        self.workdir = workdir
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.deep_lock = threading.Semaphore(1)        # one Claude CLI process at a time (RAM)
        self.li_lock, self.li_last = threading.Lock(), 0.0
        self.wake = threading.Event()
        self.threads = []

    def start(self):
        self.store.x("UPDATE jobs SET state='queued' WHERE state='processing'")      # crash recovery
        n = max(1, min(4, int(self.settings.get()["scan"].get("workers") or 2)))
        for i in range(n):
            t = threading.Thread(target=self._loop, name=f"scout-{i}", daemon=True)
            t.start()
            self.threads.append(t)

    # ---- intake
    def ingest(self, items: list, via="scan") -> dict:
        added, known, need_page = 0, 0, []
        for it in items or []:
            if not it.get("url"):
                continue
            key, source, url = canonical(it["url"])
            row = self.store.by_key(key)
            fields = {k: it.get(k) for k in ("title", "company", "location") if it.get(k)}
            if it.get("posted_label"):
                fields["posted_label"] = it["posted_label"]
                fields["posted_days"] = parse_age_days(it["posted_label"])
            if it.get("applicants") not in (None, ""):
                fields["applicants"] = parse_applicants(it["applicants"])
            if it.get("easy_apply") is not None:
                fields["easy_apply"] = 1 if it.get("easy_apply") else 0
            text = (it.get("text") or "").strip()
            if row:
                known += 1
                upd = {k: v for k, v in fields.items() if not row.get(k) and v is not None}
                if text and not row.get("text"):
                    upd.update(text=text[:20000])
                    if row["state"] in ("needs_page", "error"):
                        upd["state"] = "queued"
                self.store.update(row["id"], **upd)
                if row["state"] == "needs_page" and not text:
                    need_page.append({"id": row["id"], "url": row["url"]})
                continue
            state = "queued" if text or source == "linkedin" else "needs_page"
            jid = self.store.insert(key=key, source=source, url=url, text=text[:20000] or None, state=state, via=via, **fields)
            self.store.event(jid, "seen", via)
            added += 1
            if state == "needs_page":
                need_page.append({"id": jid, "url": url})
        if added:
            self.wake.set()
        return {"added": added, "known": known, "need_page": need_page}

    def page(self, p: dict) -> dict:
        """The extension read a job page: store its text (adds the job if new)."""
        if len((p.get("text") or "").strip()) < 150:
            key, _, _ = canonical(p.get("url", ""))
            row = self.store.by_key(key)
            if row and row["state"] == "needs_page":
                if p.get("no_access"):
                    host = urlparse(p.get("url", "")).netloc
                    self.store.update(row["id"], error=f"The extension is not allowed to read {host} yet. Press 'Read waiting "
                                                        "pages' in the extension and click Allow.")
                elif p.get("blocked"):
                    self.store.update(row["id"], error="The site showed a bot check. Open the job yourself (with passive "
                                                        "mode on it is sent automatically) or press Retry later.")
                else:
                    self.store.update(row["id"], state="error", error="The page had no readable job description")
            return {"ok": False, "error": "no access to this site" if p.get("no_access") else
                    "blocked by a bot check" if p.get("blocked") else "no description found"}
        if p.get("health"):
            h = self.store.kv_get("adapter_health", {})
            h[p.get("adapter") or "generic"] = {**p["health"], "at": time.strftime("%Y-%m-%d %H:%M"), "url": p.get("url")}
            self.store.kv_set("adapter_health", h)
        r = self.ingest([p], via=p.get("via") or "page")
        return {"ok": True, **r}

    # ---- worker
    def _loop(self):
        while True:
            try:
                if self.settings.get()["scan"].get("paused"):
                    time.sleep(3)
                    continue
                job = self.store.claim()
                if not job:
                    self.wake.wait(5)
                    self.wake.clear()
                    continue
                self.process(job)
            except Exception:
                traceback.print_exc()
                time.sleep(2)

    def _fetch_linkedin(self, url):
        with self.li_lock:                                     # be gentle with LinkedIn: 1 request / 3-6 s
            wait = self.li_last + random.uniform(3, 6) - time.time()
            if wait > 0:
                time.sleep(wait)
            try:
                return fetch_job(url)
            finally:
                self.li_last = time.time()

    def process(self, job: dict):
        jid = job["id"]
        st = self.settings.get()
        prefs, eng = st["prefs"], st["engines"]
        try:
            if not job.get("text"):
                if job["source"] != "linkedin":
                    return self.store.update(jid, state="needs_page")
                try:
                    f = self._fetch_linkedin(job["url"])
                except Exception as exc:
                    return self.store.update(jid, state="needs_page", error=str(exc)[:300])
                upd = {"text": f["text"], "title": job.get("title") or f.get("title"),
                       "company": job.get("company") or f.get("company"), "location": job.get("location") or f.get("location")}
                if f.get("posted_label") and job.get("posted_days") is None:
                    upd.update(posted_label=f["posted_label"], posted_days=parse_age_days(f["posted_label"]), seen_at=time.time())
                if f.get("applicants_label") and job.get("applicants") is None:
                    upd["applicants"] = parse_applicants(f["applicants_label"])
                self.store.update(jid, **upd)
                job.update(upd)
            job["work_mode"] = job.get("work_mode") if job.get("work_mode") in WORK_MODES else detect_mode(job)
            th, tc = text_hash(job["text"]), norm_key(job.get("title"), job.get("company"))
            self.store.update(jid, work_mode=job["work_mode"], text_hash=th, tc_key=tc if job.get("company") else None)

            # ---- stage 1
            if not job.get("force"):
                dup = self.store.one("SELECT id FROM jobs WHERE id<>? AND (text_hash=? OR (tc_key IS NOT NULL AND tc_key=?)) "
                                     "AND state NOT IN ('error','needs_page','queued','processing') ORDER BY id LIMIT 1",
                                     (jid, th, tc if job.get("company") else "\x00"))
                if dup:
                    return self.store.update(jid, state="duplicate", dup_of=dup["id"], reason=f"Same job as #{dup['id']}")
                reason = rule_filter(job, prefs)
                if reason:
                    self.store.event(jid, "filtered", reason)
                    return self.store.update(jid, state="filtered", reason=reason, stage=1)

            # ---- stage 2
            candidate = self.profile.summary_md() or self.cv_text() or ""
            if len(candidate) < 100:
                raise RuntimeError("No CV or profile yet. Upload your CV in CV Tailor first.")
            system, prompt = engine.build_screen_prompt(job, candidate, prefs)
            data, used = engine.call_chain(engine.chain(eng.get("screen") or "groq"), system, prompt, engine.SCREEN_SCHEMA,
                                           self.workdir, tag=f"screen_{jid}", timeout=120, validate=engine.validate_screen)
            fit, stage = scoring.job_fit(data["requirements"]), 2
            # ---- stage 3
            if st["scan"].get("deep_check") and fit is not None and fit >= float(prefs.get("deep_min") or 60):
                deep_eng = engine.chain(eng.get("deep") or "", extra=("sonnet", "nemotron", "openai", "anthropic", "gemini"))
                if deep_eng and deep_eng[0] != used:
                    with self.deep_lock:
                        system, prompt = engine.build_screen_prompt(job, self.profile.summary_md() or "(see CV)", prefs,
                                                                    full_cv=self.cv_text())
                        try:
                            d2, u2 = engine.call_chain(deep_eng, system, prompt, engine.SCREEN_SCHEMA, self.workdir,
                                                       tag=f"deep_{jid}", timeout=300, validate=engine.validate_screen)
                            data, used, stage = d2, u2, 3
                            fit = scoring.job_fit(data["requirements"])
                        except Exception as exc:          # keep the stage-2 result
                            data["deep_error"] = str(exc)[:300]
            data["engine"] = engine.engine_label(used)
            job.update(fit=fit)
            upd = {"fit": fit, "verdict": scoring.verdict(fit), "screen": json.dumps(data, ensure_ascii=False),
                   "engine": data["engine"], "stage": stage, "profile_version": self.profile.version(), "error": None,
                   "priority": priority(job), "reason": None}
            for k in ("title", "company", "location"):
                if not job.get(k) and data.get(k):
                    upd[k] = data[k]
            if data.get("work_mode") in WORK_MODES:
                upd["work_mode"] = data["work_mode"]
            ok = fit is not None and fit >= float(prefs.get("threshold") or 70)
            upd["state"] = "shortlisted" if ok else "low_fit"
            if not ok:
                upd["reason"] = f"Fit {fit}% is below your {prefs.get('threshold')}% threshold"
            self.store.update(jid, **upd)
            self.store.event(jid, upd["state"], f"fit {fit} via {data['engine']}")
        except Exception as exc:
            traceback.print_exc()
            attempts = (job.get("attempts") or 0) + 1
            self.store.update(jid, state="error", error=str(exc)[:600], attempts=attempts)

    # ---- actions
    def action(self, jid: int, action: str, **kw):
        job = self.store.get(jid)
        if not job:
            raise ValueError("Unknown job")
        if action == "skip":
            self.store.update(jid, state="skipped", reason=(kw.get("reason") or "Skipped by you"))
        elif action in ("rescreen", "retry"):
            self.store.update(jid, state="queued" if job.get("text") or job["source"] == "linkedin" else "needs_page",
                              error=None, reason=None)
        elif action == "force":            # screen anyway, ignoring the rule filter
            self.store.update(jid, state="queued", force=1, error=None, reason=None)
        elif action == "tailored":
            self.store.update(jid, state="tailored", run_id=kw.get("run_id"), folder=kw.get("folder"))
        elif action == "delete":
            self.store.x("DELETE FROM jobs WHERE id=?", (jid,))
            return
        else:
            raise ValueError("Unknown action")
        self.store.event(jid, action, kw.get("reason") or "")
        self.wake.set()

    def jobs_rev(self) -> str:
        r = self.store.one("SELECT MAX(updated) u, COUNT(*) n FROM jobs")
        return f"{r['u']}|{r['n']}" if r else ""

    def reevaluate(self) -> dict:
        """Filters changed: re-apply the rules and the threshold to scanned jobs at once, without AI.
        Jobs that now pass the rules but were never screened go to the AI queue."""
        prefs = self.settings.get()["prefs"]
        thr = float(prefs.get("threshold") or 70)
        out = {"filtered": 0, "shortlisted": 0, "low_fit": 0, "queued": 0}
        for job in self.store.q("SELECT * FROM jobs WHERE state IN ('filtered','low_fit','shortlisted') AND text IS NOT NULL"):
            reason = None if job.get("force") else rule_filter(job, prefs)
            if reason:
                upd = {"state": "filtered", "reason": reason}
            elif job.get("screen") and job.get("fit") is not None:
                ok = job["fit"] >= thr
                upd = {"state": "shortlisted" if ok else "low_fit", "priority": priority(job),
                       "reason": None if ok else f"Fit {job['fit']}% is below your {thr:g}% threshold"}
            else:
                upd = {"state": "queued", "reason": None}
            if upd["state"] != job["state"] or upd.get("reason") != job.get("reason"):
                self.store.update(job["id"], **upd)
            out[upd["state"]] += 1
        if out["queued"]:
            self.wake.set()
        return out

    def requeue_active(self, why: str, limit=150) -> int:
        """Your CV or profile changed: screen recent, still-open jobs again so their fit is current."""
        max_age = float(self.settings.get()["prefs"].get("max_age_days") or 9999)
        n = 0
        for job in self.store.q("SELECT * FROM jobs WHERE state IN ('shortlisted','low_fit') ORDER BY id DESC LIMIT ?", (limit,)):
            age = current_age(job)
            if age is None or age <= max_age:
                self.store.update(job["id"], state="queued", error=None)
                self.store.event(job["id"], "requeued", why)
                n += 1
        if n:
            self.wake.set()
        return n

    def rescreen_all(self, states=("low_fit", "shortlisted", "filtered")):
        n = self.store.x(f"UPDATE jobs SET state='queued', error=NULL WHERE state IN ({','.join('?' * len(states))})", states)
        self.wake.set()
        return n
