"""Atelier (formerly CV Tailor) - local web app that tailors a CV to a job with Claude Code or NVIDIA Nemotron.

Run:  python app.py   (or start.bat)  ->  http://localhost:8765
Word CVs are edited in place, so the original formatting is kept exactly.
"""
import base64
import hashlib
import json
import secrets
import os
import re
import shutil
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote, quote

ROOT = Path(__file__).resolve().parent


def load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                k = k.strip().strip("'\"").removeprefix("export ").strip()     # tolerate a stray quote or 'export '
                if k:
                    os.environ.setdefault(k, v.strip().strip('"').strip("'"))


load_env()

from cvt import docx_edit, engine, render, scoring  # noqa: E402  (after .env is loaded)
from cvt import scout as scoutmod  # noqa: E402
from cvt.profile import Profile, cv_hash  # noqa: E402
from cvt.store import Store  # noqa: E402
from cvt.extract import extract_text  # noqa: E402
from cvt.jobfetch import fetch_job  # noqa: E402

STATIC = ROOT / "static"
RUNS = ROOT / "runs"
CACHE = ROOT / "cache"
APPS = ROOT / "applications"      # one readable folder per job: CV, cover letter, job text, application.json
DATA = ROOT / "data"              # scout.db, settings.json, token (git-ignored)
for d in (RUNS, CACHE, APPS, DATA):
    d.mkdir(exist_ok=True)
STATE_FILE = CACHE / "state.json"
PORT = int(os.environ.get("CV_TAILOR_PORT", "8765"))
# Job search (Chrome extension, job inbox, background job checking) is switched OFF for now to keep the app simple.
# Nothing is deleted: set CV_TAILOR_JOB_SCOUT=1 in .env to switch it back on.
JOB_SCOUT = os.environ.get("CV_TAILOR_JOB_SCOUT", "0") == "1"
STATUSES = ["not_applied", "applied", "interview", "offer", "rejected"]

JOBS, JOBS_LOCK = {}, threading.Lock()

TOKEN_FILE = DATA / "token"
if not TOKEN_FILE.exists():
    TOKEN_FILE.write_text(secrets.token_urlsafe(24), encoding="utf-8")
TOKEN = TOKEN_FILE.read_text(encoding="utf-8").strip()
STORE = Store(DATA / "scout.db")
SETTINGS = scoutmod.Settings(DATA / "settings.json")
PROFILE = Profile(ROOT / "profile")


def cv_text_cached() -> str:
    f = CACHE / "cv_text.txt"
    return f.read_text(encoding="utf-8") if f.exists() else ""


SCOUT = scoutmod.Scout(STORE, SETTINGS, PROFILE, cv_text_cached, DATA / "work")


def set_job(jid, **kw):
    with JOBS_LOCK:
        JOBS.setdefault(jid, {}).update(kw)


def start_job(target, *args) -> str:
    jid = uuid.uuid4().hex
    set_job(jid, status="running", step="Starting...")

    def wrap():
        try:
            target(jid, *args)
        except Exception as exc:
            traceback.print_exc()
            set_job(jid, status="error", error=str(exc))
    threading.Thread(target=wrap, daemon=True).start()
    return jid

# --------------------------------------------------------------------------- state / cache


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


STATE_LOCK = threading.Lock()


def save_state(**kw):
    with STATE_LOCK:
        st = load_state()
        st.update(kw)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATE_FILE)        # readers never see a half-written file


CV_LOCK = threading.Lock()          # two uploads at the same time (two tabs) must not delete each other's file


def cache_cv(name: str, data: bytes, text: str):
    with CV_LOCK:
        before = cv_hash((CACHE / "cv_text.txt").read_text(encoding="utf-8")) if (CACHE / "cv_text.txt").exists() else ""
        ext = Path(name).suffix.lower() or ".txt"
        for old in CACHE.glob("cv_source.*"):
            if old.suffix.lower() != ext:
                old.unlink(missing_ok=True)
        (CACHE / f"cv_source{ext}").write_bytes(data)
        (CACHE / "cv_text.txt").write_text(text, encoding="utf-8")
        save_state(cv={"name": name, "ext": ext, "saved": time.strftime("%Y-%m-%d %H:%M")})
    if JOB_SCOUT and before != cv_hash(text) and "SCOUT" in globals():
        # A profile summarises the CV, so with a profile the jobs are re-screened after the profile is rebuilt.
        if not PROFILE.version():
            SCOUT.requeue_active("CV changed")


def cached_cv():
    cv = load_state().get("cv")
    if not cv or "ext" not in cv:
        return None
    f = CACHE / f"cv_source{cv['ext']}"
    if not f.exists():
        return None
    return cv["name"], f.read_bytes()


def read_meta(run_dir: Path) -> dict:
    return json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))


def write_meta(run_dir: Path, meta: dict):
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def safe_name(s: str, n=40) -> str:
    return re.sub(r"[^\w\-]+", "_", s or "").strip("_")[:n]

# --------------------------------------------------------------------------- tailoring

PINS = DATA / "analysis"          # the job's keyword + requirement lists, saved once so scores repeat run to run
PIN_LOCK = threading.Lock()


def _pin_file(jd_text: str, jd_url: str = "") -> Path:
    """Keyed by the job link when there is one (a re-fetched posting can differ, e.g. its applicant count), else its text."""
    key = job_key({"jd_url": jd_url}) if jd_url else " ".join(jd_text.split())
    return PINS / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:20] + ".json")


def _req_key(cv_text: str, profile_md: str) -> str:
    return hashlib.sha1((" ".join(cv_text.split()) + "|" + (profile_md or "")).encode("utf-8")).hexdigest()[:20]


def load_pin(jd_text: str, cv_text: str, profile_md: str, jd_url: str = "") -> dict:
    """{'keywords': [...] or None, 'requirements': [...] or None} saved by an earlier run of the same job."""
    try:
        d = json.loads(_pin_file(jd_text, jd_url).read_text(encoding="utf-8"))
    except Exception:
        return {"keywords": None, "requirements": None}
    return {"keywords": d.get("keywords"), "requirements": (d.get("requirements") or {}).get(_req_key(cv_text, profile_md))}


def save_pin(jd_text: str, cv_text: str, profile_md: str, keywords: list, requirements: list, jd_url: str = ""):
    with PIN_LOCK:
        PINS.mkdir(parents=True, exist_ok=True)
        f = _pin_file(jd_text, jd_url)
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        if keywords and not d.get("keywords"):
            d["keywords"] = [{k: kw.get(k) for k in ("term", "variants", "category", "importance", "note")} for kw in keywords]
        rk = _req_key(cv_text, profile_md)
        if requirements and rk not in d.setdefault("requirements", {}):
            d["requirements"][rk] = requirements
        f.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")


def apply_pin(data: dict, pin: dict):
    """Use the saved lists instead of this run's fresh guesses (notes on how a keyword was used stay from this run)."""
    if pin.get("keywords"):
        notes = {str(k.get("term", "")).lower(): k.get("note") for k in data.get("keywords") or []}
        data["keywords"] = [dict(k, note=notes.get(str(k.get("term", "")).lower()) or k.get("note") or "") for k in pin["keywords"]]
    if pin.get("requirements"):
        data["requirements"] = [dict(r) for r in pin["requirements"]]


def tailor_worker(jid: str, run_dir: Path, opts: dict, instruction: str | None = None):
    meta = read_meta(run_dir)
    mode, v = meta["mode"], meta.get("version", 0)
    model = opts.get("model", "")
    label = engine.engine_label(model)
    original_text = (run_dir / "cv_original.txt").read_text(encoding="utf-8")
    jd_text = (run_dir / "jd.txt").read_text(encoding="utf-8")
    prev = json.loads((run_dir / f"result_v{v}.json").read_text(encoding="utf-8")) if instruction and v else None
    prev_analysis = {k: prev.get(k) for k in ("requirements", "red_flags", "keywords")} if prev else None
    new_v = v + 1
    profile_md = PROFILE.summary_md() if opts.get("use_profile", True) else ""
    # Same job + same CV + same profile -> same keyword and requirement lists -> same scores.
    pin = {"keywords": prev.get("keywords"), "requirements": prev.get("requirements")} if prev else \
        load_pin(jd_text, original_text, profile_md, meta.get("jd_url", ""))

    # Render the original Word file to PDF in parallel (page count + side-by-side view)
    orig_thread = None
    if mode == "docx" and not (run_dir / "original.pdf").exists():
        orig_thread = threading.Thread(target=render.docx_to_pdf, args=(run_dir / "source.docx", run_dir / "original.pdf"))
        orig_thread.start()

    set_job(jid, step=f"{label} is {'applying your changes' if instruction else 'reading the job and rewriting your CV'}... "
                      "(1-4 minutes)")
    def switched(old, new):
        set_job(jid, step=f"{engine.engine_label(old)} is out of credits or rate-limited; switched to {engine.engine_label(new)}...")
    docx_out = run_dir / f"tailored_v{new_v}.docx"
    pdf_out = run_dir / f"tailored_v{new_v}.pdf"
    asks = engine.split_instructions(opts.get("notes", ""))

    def generate(o):
        diff = None
        if mode == "docx":
            src = run_dir / (f"tailored_v{v}.docx" if instruction and v else meta.get("start_docx", "source.docx"))
            _, items = docx_edit.read_paragraphs(src)
            system, prompt = engine.build_tailor_prompt("docx", original_text, jd_text, o, paragraphs=docx_edit.for_prompt(items),
                                                        base_text=meta.get("start_docx"), instruction=instruction,
                                                        prev_analysis=prev_analysis, profile_md=profile_md)
            data, used = engine.call_fallback(system, prompt, engine.schema("docx"), model, run_dir, on_switch=switched)
            set_job(jid, step="Applying the edits to your Word file...")
            diff = docx_edit.apply_edits(src, docx_out, data.get("edits"))
            after_text = docx_edit.doc_text(docx_out)
        else:
            base_text = None
            if prev:
                base_text = render.cv_to_text(prev)
            elif (run_dir / "base_cv.txt").exists():
                base_text = (run_dir / "base_cv.txt").read_text(encoding="utf-8")
            system, prompt = engine.build_tailor_prompt("template", original_text, jd_text, o, base_text=base_text,
                                                        instruction=instruction, prev_analysis=prev_analysis, profile_md=profile_md)
            data, used = engine.call_fallback(system, prompt, engine.schema("template"), model, run_dir, on_switch=switched)
            if not isinstance(data.get("cv"), dict) or not data["cv"].get("sections"):
                raise RuntimeError("The AI returned an incomplete CV. Try again or pick another model.")
            render.normalize(data)
            after_text = render.cv_to_text(data)
        return data, used, diff, after_text

    data, used, diff, after_text = generate(opts)
    missing = scoring.check_instructions(data, asks, after_text)
    if missing:   # a requested skill was claimed but isn't in the CV: one more pass that names exactly what was missed
        set_job(jid, step=f"Some of your requests were missed ({', '.join(missing)}); asking {engine.engine_label(used)} to apply them...")
        retry = dict(opts, notes=(opts.get("notes", "").rstrip() + "\nThe last attempt did not show these requested skills "
                                  "anywhere in the CV: " + ", ".join(missing) + ". Show each one clearly (PART D) using real "
                                  "evidence, or report it as not_done with the honest reason."))
        try:
            data, used, diff, after_text = generate(retry)
            scoring.check_instructions(data, asks, after_text)
        except Exception as exc:          # keep the first result; the report already says what was missed
            (run_dir / "retry_error.txt").write_text(str(exc), encoding="utf-8")

    if mode == "docx":
        set_job(jid, step="Making the PDF with your formatting...")
        render.docx_to_pdf(docx_out, pdf_out)
    else:
        set_job(jid, step="Building PDF and DOCX...")
        (run_dir / f"tailored_v{new_v}.html").write_text(render.render_html(data, highlight=False), encoding="utf-8")
        render.render_docx(data, docx_out)
        try:
            render.render_pdf(run_dir / f"tailored_v{new_v}.html", pdf_out)
        except Exception as exc:
            (run_dir / "pdf_error.txt").write_text(str(exc), encoding="utf-8")

    for k in engine.ANALYSIS_REQUIRED:
        data.setdefault(k, "" if k in ("job_title", "company", "candidate_years", "fit_summary") else [])
    apply_pin(data, pin)
    if orig_thread:
        orig_thread.join(timeout=200)
    pages_before = meta.get("pages_before") or render.pdf_pages(run_dir / "original.pdf")
    pages_after = render.pdf_pages(pdf_out) if pdf_out.exists() else None
    scoring.score_result(data, original_text, after_text, pages_before, pages_after)
    if not prev:
        save_pin(jd_text, original_text, profile_md, data["keywords"], data["requirements"], meta.get("jd_url", ""))
    if mode == "template":  # highlight preview needs the computed keyword statuses
        (run_dir / f"preview_v{new_v}.html").write_text(render.render_html(data, highlight=True), encoding="utf-8")
    data["ats"] = scoring.ats_check(after_text, docx_out if mode == "docx" else None, pages_before, pages_after, data["keywords"])
    data["diff"] = diff
    data["engine"] = engine.engine_label(used)
    (run_dir / f"result_v{new_v}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / f"tailored_v{new_v}.txt").write_text(after_text, encoding="utf-8")

    name = next((l.strip() for l in original_text.splitlines() if l.strip()), "CV")
    target = safe_name(data.get("company") or data.get("job_title"), 30)
    sc = data["scores"]
    meta.update(version=new_v, opts=opts, updated=time.strftime("%Y-%m-%d %H:%M"), pages_before=pages_before,
                job_title=data.get("job_title", ""), company=data.get("company", ""), fit=sc["fit"],
                match_before=sc["match_before"], match_after=sc["match_after"],
                download_base=f"{safe_name(name, 30)}_CV_{target}".strip("_"),
                cover_base=f"{safe_name(name, 30)}_Cover_Letter_{target}".strip("_"))
    write_meta(run_dir, meta)
    save_state(last_run=run_dir.name)
    folder = sync_app(run_dir.name)
    if meta.get("scout_id"):
        try:
            SCOUT.action(int(meta["scout_id"]), "tailored", run_id=run_dir.name, folder=folder)
        except Exception:
            traceback.print_exc()
    set_job(jid, status="done", step="Done", result=payload(run_dir.name))


PROFILE_JOB = {"id": None}         # the profile update in progress, so a reloaded page can show it again


def profile_job():
    jid = PROFILE_JOB["id"]
    with JOBS_LOCK:
        j = dict(JOBS.get(jid) or {}) if jid else {}
    return {"id": jid, "status": j.get("status"), "step": j.get("step")} if j.get("status") == "running" else None


def profile_worker(jid: str, model: str):
    data = PROFILE.build(cv_text_cached(), model, DATA / "work", log=lambda m: set_job(jid, step=m))
    n = SCOUT.requeue_active("profile rebuilt") if JOB_SCOUT else 0   # keep job fits in step (only while job search is on)
    set_job(jid, status="done", step="Done", result={"profile": data, "requeued": n})


KW_SCHEMA = {"type": "object", "required": ["keywords"], "properties": {"keywords": {"type": "array", "items": {
    "type": "object", "required": ["term", "why"],
    "properties": {"term": {"type": "string", "description": "1-3 words, as the job writes it"},
                   "why": {"type": "string", "description": "Under 12 words: why it matters for this job"}}}}}}
KW_SYSTEM = """You pick the keywords a recruiter and an ATS will look for in a CV for ONE job posting.
Output ONLY the JSON requested. Each term is a skill, tool, method, domain or qualification named or clearly implied
by the posting, 1-3 words, written the way the posting writes it. Most important first. No soft filler
("team player", "passionate"). Never repeat a term from the exclude list, nor a synonym of one."""
_KW_CACHE: dict = {}
_KW_LOCKS: dict = {}
_KW_GUARD = threading.Lock()


def job_keywords(jd_text: str, exclude: list, n: int = 8) -> list:
    """Keyword chips for the 'Make it' step: fast engine first, cached per job + exclude list."""
    jd = (jd_text or "").strip()[:12000]
    if len(jd.split()) < 25:
        raise ValueError("Add the job first (at least a few lines of the description).")
    key = hashlib.sha1((jd + "|" + "|".join(sorted(x.lower() for x in exclude))).encode("utf-8")).hexdigest()
    with _KW_GUARD:
        lock = _KW_LOCKS.setdefault(key, threading.Lock())
    with lock:                       # a second request for the same job waits for the first instead of asking again
        if key in _KW_CACHE:
            return _KW_CACHE[key]
        return _job_keywords_ask(jd, exclude, n, key)


def _job_keywords_ask(jd, exclude, n, key) -> list:
    prompt = (f"Exclude these terms (already shown): {', '.join(exclude) or 'none'}\n"
              f"Give the next {n} most important keywords.\n\nJOB POSTING:\n{jd}")
    engines = engine.chain("groq")            # fastest engine first; the rest are fallbacks
    data, _ = engine.call_chain(engines, KW_SYSTEM, prompt, KW_SCHEMA, CACHE, tag="keywords", timeout=90,
                                validate=lambda d: d["keywords"][0]["term"])
    seen, out = {x.lower() for x in exclude}, []
    for k in data["keywords"]:
        t = " ".join(str(k.get("term", "")).split())[:40]
        if t and t.lower() not in seen:
            seen.add(t.lower()); out.append({"term": t, "why": str(k.get("why", ""))[:120]})
    _KW_CACHE[key] = out[:n]
    return out[:n]


def fetch_job_warm(url: str) -> dict:
    """Fetch a job posting and start finding its keywords at once, so the skill chips are ready when asked for."""
    j = fetch_job(url)
    def warm():
        try:
            job_keywords(j.get("text", ""), [])
        except Exception:
            pass
    threading.Thread(target=warm, daemon=True).start()
    return j


def profile_stale() -> bool:
    d = PROFILE.data()
    return bool(d and d.get("cv_hash") and cv_text_cached() and d["cv_hash"] != cv_hash(cv_text_cached()))


def sync_info() -> dict:
    st = SETTINGS.get()
    return {"settings_rev": SETTINGS.rev(), "jobs_rev": SCOUT.jobs_rev(), "profile_version": PROFILE.version(),
            "profile_stale": profile_stale(), "cv_saved": (load_state().get("cv") or {}).get("saved"),
            "setup_done": st["setup"].get("done"), "setup_mode": st["setup"].get("mode"), "job_scout": JOB_SCOUT}


def scout_job_row(r: dict, full=False) -> dict:
    out = {k: r.get(k) for k in ("id", "key", "source", "url", "title", "company", "location", "work_mode", "posted_label",
                                 "applicants", "easy_apply", "state", "reason", "fit", "verdict", "engine", "stage",
                                 "run_id", "folder", "error", "first_seen", "updated", "via")}
    age = scoutmod.current_age(r)
    out["age_days"] = None if age is None else round(age, 1)
    out["priority"] = scoutmod.priority(r) if r.get("fit") is not None else None
    sc = json.loads(r["screen"]) if r.get("screen") else {}
    out["critical"] = sum(1 for f in sc.get("red_flags") or [] if f.get("severity") == "critical")
    out["warnings"] = sum(1 for f in sc.get("red_flags") or [] if f.get("severity") != "critical")
    out["summary"] = sc.get("summary", "")
    if r.get("folder"):
        out["app_status"] = read_app(APPS / r["folder"]).get("status")
    if full:
        out["text"], out["screen"] = r.get("text") or "", sc
    return out


def kit_worker(jid: str, run_dir: Path, model: str):
    meta = read_meta(run_dir)
    v = meta["version"]
    data = json.loads((run_dir / f"result_v{v}.json").read_text(encoding="utf-8"))
    cv_text = (run_dir / f"tailored_v{v}.txt").read_text(encoding="utf-8")
    jd_text = (run_dir / "jd.txt").read_text(encoding="utf-8")
    set_job(jid, step=f"{engine.engine_label(model)} is writing your cover letter, messages and interview prep...")
    system, prompt = engine.build_kit_prompt(cv_text, jd_text, data)
    kit, _ = engine.call_fallback(system, prompt, engine.KIT_SCHEMA, model, run_dir, tag="kit",
                                  on_switch=lambda o, n: set_job(jid, step=f"Switched to {engine.engine_label(n)}..."))
    (run_dir / "kit.json").write_text(json.dumps(kit, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [l.strip() for l in cv_text.splitlines() if l.strip()]
    contact = next((l for l in lines[:6] if "@" in l or re.search(r"\+?\d[\d\s]{7,}", l)), "")
    render.cover_letter_docx(kit.get("cover_letter", ""), lines[0] if lines else "", contact, run_dir / "cover_letter.docx")
    sync_app(run_dir.name)
    set_job(jid, status="done", step="Done", result=payload(run_dir.name))


def payload(run_id: str):
    run_dir = RUNS / run_id
    meta = read_meta(run_dir)
    v = meta.get("version", 0)
    if not v:
        return None
    data = json.loads((run_dir / f"result_v{v}.json").read_text(encoding="utf-8"))
    base = f"/runs/{run_id}"

    def url(name):
        return f"{base}/{name}" if (run_dir / name).exists() else None
    kit = json.loads((run_dir / "kit.json").read_text(encoding="utf-8")) if (run_dir / "kit.json").exists() else None
    if kit:                    # links come from the current settings, so newly added websites show up at once
        cvf = run_dir / f"tailored_v{v}.txt"
        kit["email_full"] = kit_email(kit, cvf.read_text(encoding="utf-8") if cvf.exists() else "")
        kit["links"] = profile_links()
    af = app_folder_for_run(run_id)
    status = read_app(af).get("status") if af else None
    jv, jn = job_version(af.name if af else None)
    return {
        "run_id": run_id, "version": v, "job_version": jv, "job_versions": jn, "mode": meta["mode"], "converted": meta.get("converted", False),
        "folder": af.name if af else None,
        "cv_name": meta.get("cv_name", ""), "status": status or meta.get("status", "not_applied"), "updated": meta.get("updated", ""),
        "jd_url": meta.get("jd_url", ""), "jd_text": (run_dir / "jd.txt").read_text(encoding="utf-8"),
        "scout_id": meta.get("scout_id"), "used_profile": bool((meta.get("opts") or {}).get("use_profile", True) and PROFILE.version()),
        "data": data, "kit": kit,
        "pdf_url": url(f"tailored_v{v}.pdf"), "docx_url": url(f"tailored_v{v}.docx"), "txt_url": url(f"tailored_v{v}.txt"),
        "preview_url": url(f"preview_v{v}.html"), "original_pdf_url": url("original.pdf"),
        "cover_docx_url": url("cover_letter.docx"),
    }


# --------------------------------------------------------------------------- applications folder

def win_safe(s: str, n=90) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", s or "")
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > n:
        s = s[:n].rsplit(" ", 1)[0]
    return s.rstrip(" .-–(,")


def read_app(folder: Path) -> dict:
    try:
        return json.loads((folder / "application.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def profile_links() -> list:
    """The candidate's own links from Settings -> About you (GitHub, portfolio, extra websites), for the email signature."""
    src = PROFILE.sources()
    out, seen = [], set()
    def add(label, u):
        u = (u or "").strip()
        if not u:
            return
        if not re.match(r"https?://", u):
            u = "https://" + u
        if u.lower().rstrip("/") not in seen:
            seen.add(u.lower().rstrip("/")); out.append({"label": label, "url": u})
    add("Portfolio", src.get("portfolio"))
    if src.get("github"):
        add("GitHub", "https://github.com/" + src["github"])
    for u in src.get("sites") or []:
        host = re.sub(r"^(https?://)?(www\.)?", "", u).split("/")[0]
        add(host.split(".")[0].capitalize() if host else "Website", u)
    return out


def kit_email(kit: dict, cv_text: str = "") -> str:
    """Ready-to-send email: short body + name + links. Older kits without a body fall back to the InMail."""
    body = (kit.get("email_body") or kit.get("inmail") or "").strip()
    name = next((l.strip() for l in (cv_text or "").splitlines() if l.strip()), "")
    sig = [name] if name and name.lower() not in body[-80:].lower() else []
    sig += [f"{l['label']}: {l['url']}" for l in profile_links()]
    return body + ("\n\n" + "\n".join(sig) if sig else "")


def kit_markdown(kit: dict) -> str:
    out = ["# Application kit", "", "## Cover letter", "", kit.get("cover_letter", ""), "",
           "## Email", "", "Subject: " + kit.get("email_subject", ""), "", kit.get("email_full") or kit.get("email_body", ""), "", "## LinkedIn connection note", "", kit.get("recruiter_note", ""), "",
           "## Message to the recruiter", "", kit.get("inmail", ""), "", "## Why do you want this role?", "", kit.get("why_role", ""), "",
           "## Likely interview questions", ""]
    for q in kit.get("interview_questions") or []:
        out += [f"### {q.get('question', '')}", "", q.get("talking_points", ""), ""]
    if kit.get("red_flag_answers"):
        out += ["## Answers to concerns", ""]
        for r in kit["red_flag_answers"]:
            out += [f"### {r.get('concern', '')}", "", r.get("answer", ""), ""]
    return "\n".join(out)


def sync_app(run_id: str):
    """Copy the latest files of a run into applications/<date job - company>/ and update application.json."""
    run_dir = RUNS / run_id
    meta = read_meta(run_dir)
    v = meta.get("version", 0)
    if not v or "mode" not in meta:
        return None
    folder = meta.get("app_folder")
    if not folder or not (APPS / folder).is_dir():
        base = win_safe(f"{(meta.get('created') or '')[:10]} {meta.get('job_title') or 'Job'}"
                        + (f" - {meta['company']}" if meta.get("company") else ""))
        folder, i = base, 2
        while (APPS / folder).exists() and read_app(APPS / folder).get("run_id") != run_id:
            folder, i = f"{base} ({i})", i + 1
        meta["app_folder"] = folder
        write_meta(run_dir, meta)
    d = APPS / folder
    d.mkdir(parents=True, exist_ok=True)
    app = read_app(d)
    cv_base = win_safe(meta.get("download_base") or "CV", 80) or "CV"
    cover_base = win_safe(meta.get("cover_base") or "Cover_Letter", 80) or "Cover_Letter"
    files = {}
    for key, src, dst in (("cv_docx", f"tailored_v{v}.docx", f"{cv_base}.docx"), ("cv_pdf", f"tailored_v{v}.pdf", f"{cv_base}.pdf"),
                          ("cv_txt", f"tailored_v{v}.txt", "CV (plain text).txt"), ("cover_docx", "cover_letter.docx", f"{cover_base}.docx"),
                          ("job", "jd.txt", "Job description.txt"), ("analysis", f"result_v{v}.json", "analysis.json"),
                          ("original_pdf", "original.pdf", "Original CV.pdf")):
        if (run_dir / src).exists():
            shutil.copy(run_dir / src, d / dst)
            files[key] = dst
    for inp in run_dir.glob("input.*"):
        dst = "Original CV" + inp.suffix
        if not (d / dst).exists():
            shutil.copy(inp, d / dst)
        files.setdefault("original", dst)
    if (run_dir / "kit.json").exists():
        kit = json.loads((run_dir / "kit.json").read_text(encoding="utf-8"))
        cvf = run_dir / f"tailored_v{v}.txt"
        kit["email_full"] = kit_email(kit, cvf.read_text(encoding="utf-8") if cvf.exists() else "")
        (d / "Application kit.md").write_text(kit_markdown(kit), encoding="utf-8")
        shutil.copy(run_dir / "kit.json", d / "kit.json")
        files["kit"] = "Application kit.md"
    for old in (app.get("files") or {}).values():          # remove files from an older naming
        if old not in files.values() and (d / old).exists() and old != "application.json":
            (d / old).unlink()
    app.update(run_id=run_id, job_title=meta.get("job_title", ""), company=meta.get("company", ""), jd_url=meta.get("jd_url", ""),
               created=meta.get("created", ""), updated=meta.get("updated", ""), version=v, mode=meta.get("mode"),
               fit=meta.get("fit"), match_before=meta.get("match_before"), match_after=meta.get("match_after"), files=files)
    app.setdefault("status", meta.get("status", "not_applied"))
    app.setdefault("status_log", meta.get("status_log", []))
    (d / "application.json").write_text(json.dumps(app, indent=2, ensure_ascii=False), encoding="utf-8")
    return folder


def app_folder_for_run(run_id: str):
    try:
        f = read_meta(RUNS / run_id).get("app_folder")
    except Exception:
        return None
    return APPS / f if f and (APPS / f).is_dir() else None


def job_key(a: dict) -> str:
    """Which job an application is for, so several CVs for one job are grouped as its versions."""
    url = (a.get("jd_url") or "").strip().lower()
    m = re.search(r"linkedin\.com/.*?(?:jobs/view/(?:[^/?#]*-)?|currentjobid=)(\d{6,})", url)
    if m:
        return "linkedin:" + m.group(1)
    if url:
        return re.sub(r"[?#].*$", "", url).rstrip("/")
    return "t:" + " ".join(f"{a.get('job_title', '')} | {a.get('company', '')}".lower().split())


def all_apps() -> list:
    out = []
    for d in APPS.iterdir():
        a = read_app(d) if d.is_dir() else {}
        if not a:
            continue
        out.append({"folder": d.name, "run_id": a.get("run_id", ""), "job_title": a.get("job_title", ""),
                    "company": a.get("company", ""), "fit": a.get("fit"), "match_before": a.get("match_before"),
                    "match_after": a.get("match_after"), "status": a.get("status", "not_applied"),
                    "created": a.get("created", ""), "updated": a.get("updated", ""), "jd_url": a.get("jd_url", ""),
                    "version": a.get("version"), "has_run": (RUNS / a.get("run_id", "_") / "meta.json").exists(),
                    "job_key": job_key(a), "status_at": ((a.get("status_log") or [[""]])[-1] or [""])[0]})
    out.sort(key=lambda r: (r["created"] or r["updated"], r["folder"]))
    seen = {}
    for r in out:                       # oldest first: version 1, 2, 3... per job
        seen[r["job_key"]] = r["job_version"] = seen.get(r["job_key"], 0) + 1
    return out


def list_runs():
    """My applications = the folders in applications/, one row per job; older CVs for it are its versions."""
    jobs = {}
    for r in all_apps():
        jobs.setdefault(r["job_key"], []).append(r)
    out = []
    for vs in jobs.values():
        latest = dict(vs[-1])
        latest["status"] = max(vs, key=lambda v: v["status_at"] or "")["status"]   # the job's latest status, from any version
        latest["versions"] = [{k: v[k] for k in ("folder", "created", "fit", "match_before", "match_after", "status", "job_version")}
                              for v in reversed(vs[:-1])]
        latest["n_versions"] = len(vs)
        out.append(latest)
    out.sort(key=lambda r: r["created"] or r["updated"], reverse=True)
    return out


def job_version(folder) -> tuple:
    """(this CV's version number for its job, how many versions the job has)."""
    if not folder:
        return 1, 1
    apps = all_apps()
    me = next((r for r in apps if r["folder"] == folder), None)
    if not me:
        return 1, 1
    return me["job_version"], sum(1 for r in apps if r["job_key"] == me["job_key"])


def folder_payload(folder: str):
    """Payload built only from an application folder (if its working run was deleted)."""
    d = APPS / folder
    a = read_app(d)
    f = a.get("files") or {}
    url = lambda k: f"/applications/{quote(folder)}/{quote(f[k])}" if k in f and (d / f[k]).exists() else None
    data = json.loads((d / f["analysis"]).read_text(encoding="utf-8")) if url("analysis") else {"scores": {}}
    kit = json.loads((d / "kit.json").read_text(encoding="utf-8")) if (d / "kit.json").exists() else None
    jv, jn = job_version(folder)
    return {"run_id": a.get("run_id", ""), "folder": folder, "readonly": True, "version": a.get("version", 1),
            "job_version": jv, "job_versions": jn,
            "mode": a.get("mode", "docx"), "converted": False, "status": a.get("status", "not_applied"),
            "updated": a.get("updated", ""), "jd_url": a.get("jd_url", ""),
            "jd_text": (d / f["job"]).read_text(encoding="utf-8") if url("job") else "", "data": data, "kit": kit,
            "pdf_url": url("cv_pdf"), "docx_url": url("cv_docx"), "txt_url": url("cv_txt"), "preview_url": None,
            "original_pdf_url": url("original_pdf"), "cover_docx_url": url("cover_docx")}

# --------------------------------------------------------------------------- HTTP

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8",
        ".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


SLOW_LOG = DATA / "slow_requests.log"
SLOW_MS = 1500


class Handler(BaseHTTPRequestHandler):
    timeout = 60                    # a stalled browser connection can't hold a server thread forever

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        """Every request runs on its own thread (ThreadingHTTPServer); slow ones are logged with their timing
        to data/slow_requests.log, so a page that hangs can be traced."""
        t0 = time.time()
        try:
            super().handle_one_request()
        finally:
            ms = (time.time() - t0) * 1000
            if ms >= SLOW_MS and getattr(self, "command", None):
                try:
                    with SLOW_LOG.open("a", encoding="utf-8") as f:
                        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {ms:7.0f} ms  {self.command} {urlparse(self.path).path}"
                                f"  threads={threading.active_count()}\n")
                except Exception:
                    pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, download_name: str | None = None):
        if not path.is_file():
            return self.send_error(404)
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(path.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self) -> bool:
        """Block DNS-rebinding: only answer requests addressed to this machine."""
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("localhost", "127.0.0.1", "[::1]")

    def token_ok(self) -> bool:
        ok = secrets.compare_digest(self.headers.get("X-CVT-Token") or "", TOKEN)
        if ok and self.headers.get("X-CVT-Client") == "extension":
            STORE.kv_set("ext_seen", time.strftime("%Y-%m-%d %H:%M:%S"))
        return ok

    def do_GET(self):
        if not self.host_ok():
            return self.send_error(403)
        url = urlparse(self.path)
        p, q = url.path, parse_qs(url.query or "")
        if p == "/api/pair" and JOB_SCOUT:    # the extension reads the token (other websites can't read this: no CORS)
            return self.send_json({"token": TOKEN, "app": "cv-tailor"})
        if p.startswith("/api/scout/") and not JOB_SCOUT:
            return self.send_json({"error": "Job search is switched off"}, 404)
        if p.startswith("/api/scout/") or p in ("/api/settings", "/api/profile", "/api/sync"):
            if not self.token_ok():
                return self.send_json({"error": "bad token"}, 401)
            return self.scout_get(p, q)
        if p in ("/", "/index.html"):
            return self.send_file(STATIC / "index.html")
        if p in ("/favicon.ico", "/favicon.svg"):
            return self.send_file(STATIC / "logo.svg")
        if p.startswith("/static/"):
            target = (STATIC / p[len("/static/"):]).resolve()
            return self.send_file(target) if STATIC.resolve() in target.parents else self.send_error(403)
        if p == "/api/state":
            st = load_state()
            cv = st.get("cv") if cached_cv() else None
            last = None
            if st.get("last_run") and (RUNS / st["last_run"] / "meta.json").exists():
                try:
                    last = payload(st["last_run"])
                except Exception:
                    last = None
            return self.send_json({"cv": cv, "last": last, "token": TOKEN, "settings": SETTINGS.get(),
                                   "profile_version": PROFILE.version(), "sync": sync_info(), "root": str(ROOT),
                                   "engines": {"claude": bool(engine.claude_exe())}, "providers": engine.providers_status(),
                                   "pdf_engine": bool(render.soffice())})
        if p == "/api/runs":
            return self.send_json({"runs": list_runs()})
        if p.startswith("/api/run/"):
            rid = safe_name(p.rsplit("/", 1)[-1], 60)
            return self.send_json(payload(rid) or {"error": "not found"})
        if p.startswith("/api/job/"):
            with JOBS_LOCK:
                job = dict(JOBS.get(p.rsplit("/", 1)[-1]) or {})
            return self.send_json(job or {"status": "error", "error": "unknown job"}, 200 if job else 404)
        if p.startswith("/api/app/"):
            folder = unquote(p[len("/api/app/"):])
            a = read_app(APPS / win_safe(folder, 200))
            if not a:
                return self.send_json({"error": "not found"})
            rid = a.get("run_id", "")
            if (RUNS / rid / "meta.json").exists():
                return self.send_json(payload(rid))
            return self.send_json(folder_payload(win_safe(folder, 200)))
        if p.startswith("/applications/"):
            target = (APPS / unquote(p[len("/applications/"):])).resolve()
            if APPS.resolve() not in target.parents:
                return self.send_error(403)
            return self.send_file(target, target.name if q.get("download") else None)
        if p.startswith("/runs/"):
            target = (RUNS / p[len("/runs/"):]).resolve()
            if RUNS.resolve() not in target.parents:
                return self.send_error(403)
            dl = None
            if q.get("download"):
                meta = read_meta(target.parent) if (target.parent / "meta.json").exists() else {}
                key = "cover_base" if target.name.startswith("cover_letter") else "download_base"
                dl = (meta.get(key) or "Tailored_CV") + target.suffix
            return self.send_file(target, dl)
        self.send_error(404)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def scout_get(self, p, q):
        if p == "/api/settings":
            return self.send_json({"settings": SETTINGS.get(), "rev": SETTINGS.rev(), "providers": engine.providers_status(),
                                   "claude": bool(engine.claude_exe())})
        if p == "/api/profile":
            return self.send_json({"sources": PROFILE.sources(), "profile": PROFILE.data(), "summary": PROFILE.summary_md(),
                                   "job": profile_job()})
        if p == "/api/sync":
            return self.send_json(sync_info())
        if p == "/api/scout/status":
            st = SETTINGS.get()
            want = st["engines"].get("screen") or "groq"
            screen_chain = engine.chain(want)
            return self.send_json({"counts": STORE.counts(), "paused": st["scan"].get("paused"),
                                   "screen_engine": screen_chain[0] if screen_chain else None, "screen_wanted": want,
                                   "screen_wanted_ok": engine.engine_ok(want),
                                   "adapter_health": STORE.kv_get("adapter_health", {}), "ext_seen": STORE.kv_get("ext_seen"),
                                   "profile_version": PROFILE.version(), "has_cv": bool(cv_text_cached()),
                                   "last_scan": STORE.kv_get("last_scan"), **sync_info()})
        if p == "/api/scout/jobs":
            view = (q.get("view") or ["inbox"])[0]
            if view == "inbox":
                rows = STORE.q("SELECT * FROM jobs WHERE state IN ('shortlisted','tailored')")
                out = [scout_job_row(r) for r in rows]
                out.sort(key=lambda r: (r["state"] == "tailored", -(r["priority"] or 0)))
            else:
                state = (q.get("state") or [""])[0]
                rows = STORE.q("SELECT * FROM jobs" + (" WHERE state=?" if state else "") + " ORDER BY id DESC LIMIT 1000",
                               (state,) if state else ())
                out = [scout_job_row(r) for r in rows]
            return self.send_json({"jobs": out, "counts": STORE.counts()})
        if p == "/api/scout/needs-page":
            n = int((q.get("limit") or ["20"])[0])
            return self.send_json({"jobs": STORE.q("SELECT id, url FROM jobs WHERE state='needs_page' ORDER BY id LIMIT ?", (n,))})
        if p.startswith("/api/scout/job/"):
            r = STORE.get(int(p.rsplit("/", 1)[-1] or 0))
            return self.send_json(scout_job_row(r, full=True) if r else {"error": "not found"}, 200 if r else 404)
        self.send_error(404)

    def scout_post(self, p, body):
        if p == "/api/settings":
            old = SETTINGS.get()
            new = SETTINGS.patch(body.get("patch") or {})
            out = {"settings": new, "rev": SETTINGS.rev()}
            if old["prefs"] != new["prefs"]:          # filters changed: re-check scanned jobs now (no AI cost)
                out["reevaluated"] = SCOUT.reevaluate()
            return self.send_json(out)
        if p == "/api/profile/sources":
            return self.send_json({"sources": PROFILE.save_sources(body)})
        if p == "/api/profile/build":
            if body.get("sources"):
                PROFILE.save_sources(body["sources"])
            running = profile_job()
            if running:                          # already updating: follow that run instead of starting a second one
                return self.send_json({"job_id": running["id"]})
            model = body.get("model", SETTINGS.get()["engines"].get("tailor", ""))
            PROFILE_JOB["id"] = start_job(profile_worker, model)
            return self.send_json({"job_id": PROFILE_JOB["id"]})
        if p == "/api/scout/ingest":
            items = body.get("items") or []
            if len(items) > 300:
                raise ValueError("Too many jobs in one request")
            r = SCOUT.ingest(items, via=body.get("via") or "scan")
            if body.get("via") == "scan":
                STORE.kv_set("last_scan", {"at": time.strftime("%Y-%m-%d %H:%M"), "page": body.get("page", ""),
                                           "found": len(items), "added": r["added"], "adapter": body.get("adapter"),
                                           "health": body.get("health")})
            return self.send_json(r)
        if p == "/api/scout/page":
            return self.send_json(SCOUT.page(body))
        if p == "/api/scout/action":
            if body.get("action") == "rescreen_all":
                return self.send_json({"ok": True, "n": SCOUT.rescreen_all()})
            SCOUT.action(int(body.get("id") or 0), body.get("action", ""), reason=body.get("reason"))
            return self.send_json({"ok": True})
        if p == "/api/scout/bulk":        # paste many job links at once
            urls = re.findall(r"https?://\S+", body.get("text") or "")
            return self.send_json(SCOUT.ingest([{"url": u.rstrip(".,;)")} for u in urls[:200]], via="bulk"))
        self.send_error(404)

    def do_POST(self):
        if not self.host_ok():
            return self.send_error(403)
        # Only JSON posts: a cross-site form can't send application/json without a CORS preflight, which we never allow.
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "JSON only"}, 415)
        try:
            body = self.read_json()
            p = urlparse(self.path).path
            if p.startswith("/api/scout/") and not JOB_SCOUT:
                return self.send_json({"error": "Job search is switched off"}, 404)
            if p.startswith("/api/scout/") or p.startswith("/api/profile") or p == "/api/settings":
                if not self.token_ok():
                    return self.send_json({"error": "bad token"}, 401)
                return self.scout_post(p, body)
            routes = {"/api/tailor": self.start_tailor, "/api/refine": self.start_refine, "/api/kit": self.start_kit,
                      "/api/fetch-job": lambda b: self.send_json(fetch_job_warm(b.get("url", ""))),
                      "/api/job-keywords": lambda b: self.send_json({"keywords": job_keywords(b.get("jd_text", ""), list(b.get("exclude") or [])[:80])}),
                      "/api/clear-cache": self.clear_cache, "/api/run-status": self.run_status,
                      "/api/open-folder": self.open_folder, "/api/cv": self.upload_cv}
            if self.path in routes:
                return routes[self.path](body)
            self.send_error(404)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, 400)

    def clear_cache(self, body):
        for f in CACHE.glob("cv_source.*"):
            f.unlink()
        (CACHE / "cv_text.txt").unlink(missing_ok=True)
        save_state(cv=None)
        self.send_json({"ok": True})

    def run_status(self, body):
        if body.get("status") not in STATUSES:
            raise ValueError("Bad status")
        d = None
        if body.get("folder"):
            d = APPS / win_safe(body["folder"], 200)
        elif body.get("run_id"):
            rid = safe_name(body["run_id"], 60)
            d = app_folder_for_run(rid) or (APPS / sync_app(rid) if (RUNS / rid / "meta.json").exists() else None)
        if not d or not (d / "application.json").exists():
            raise ValueError("Application not found")
        key = job_key(read_app(d))
        # Status belongs to the job: every version of it gets the same status.
        for folder in [d] + [APPS / r["folder"] for r in all_apps() if r["job_key"] == key and r["folder"] != d.name]:
            a = read_app(folder)
            a["status"] = body["status"]
            a.setdefault("status_log", []).append([time.strftime("%Y-%m-%d %H:%M:%S"), body["status"]])
            (folder / "application.json").write_text(json.dumps(a, indent=2, ensure_ascii=False), encoding="utf-8")
        self.send_json({"ok": True})

    def open_folder(self, body):
        d = APPS / win_safe(body["folder"], 200) if body.get("folder") else APPS
        if not d.is_dir():
            raise ValueError("Folder not found")
        os.startfile(str(d))  # opens Windows Explorer
        self.send_json({"ok": True})

    def upload_cv(self, body):
        """Save a CV without tailoring (setup wizard)."""
        f = body.get("cv_file") or {}
        if not f.get("b64"):
            raise ValueError("Choose your CV file.")
        name, data = f["name"], base64.b64decode(f["b64"])
        if Path(name).suffix.lower() not in (".docx", ".pdf", ".txt", ".md"):
            raise ValueError("Use a Word (.docx), PDF or text file.")
        text = extract_text(name, data)
        if len(text) < 50:
            raise ValueError("Could not read enough text from the CV (is it a scanned image?). Upload the Word version.")
        cache_cv(name, data, text)
        self.send_json({"cv": load_state().get("cv"), "chars": len(text), "profile_stale": profile_stale()})

    def start_tailor(self, body):
        # ---- CV: new upload, pasted text, or the saved one
        if body.get("cv_file"):
            cv_name, cv_bytes = body["cv_file"]["name"], base64.b64decode(body["cv_file"]["b64"])
        elif (body.get("cv_text") or "").strip():
            cv_name, cv_bytes = "Pasted CV.txt", body["cv_text"].strip().encode("utf-8")
        else:
            c = cached_cv()
            if not c:
                raise ValueError("Upload your CV first.")
            cv_name, cv_bytes = c
        ext = Path(cv_name).suffix.lower() or ".txt"
        cv_text = extract_text(cv_name, cv_bytes)
        if len(cv_text) < 50:
            raise ValueError("Could not read enough text from the CV (is it a scanned image?). Upload the Word version.")
        if body.get("cv_file") or (body.get("cv_text") or "").strip():
            cache_cv(cv_name, cv_bytes, cv_text)
        # ---- job
        jd_text = (body.get("jd_text") or "").strip()
        jd_url = (body.get("jd_url") or "").strip()
        if body.get("jd_file"):
            f = body["jd_file"]
            jd_text = (jd_text + "\n\n" + extract_text(f["name"], base64.b64decode(f["b64"]))).strip()
        if jd_url and len(jd_text) < 50:
            jd_text = fetch_job(jd_url)["text"]
        if len(jd_text) < 50:
            raise ValueError("Paste a job link or the job description.")
        # ---- run folder
        run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        run_dir = RUNS / run_id
        run_dir.mkdir(parents=True)
        (run_dir / f"input{ext}").write_bytes(cv_bytes)
        (run_dir / "cv_original.txt").write_text(cv_text, encoding="utf-8")
        (run_dir / "jd.txt").write_text(jd_text, encoding="utf-8")
        meta = {"version": 0, "cv_name": cv_name, "jd_url": jd_url, "created": time.strftime("%Y-%m-%d %H:%M"),
                "status": "not_applied", "converted": False}
        if body.get("scout_id"):
            meta["scout_id"] = int(body["scout_id"])
        if ext == ".docx":
            meta["mode"] = "docx"
            shutil.copy(run_dir / "input.docx", run_dir / "source.docx")
        elif ext == ".pdf" and body.get("pdf_mode") == "convert":
            from pdf2docx import Converter
            conv = Converter(str(run_dir / "input.pdf"))
            try:
                conv.convert(str(run_dir / "source.docx"))
            finally:
                conv.close()
            docx_edit.fix_converted(run_dir / "source.docx", run_dir / "input.pdf")
            meta.update(mode="docx", converted=True)
        else:
            meta["mode"] = "template"
        if ext == ".pdf":
            shutil.copy(run_dir / "input.pdf", run_dir / "original.pdf")
            meta["pages_before"] = render.pdf_pages(run_dir / "original.pdf")
        # ---- optionally start from the last tailored version
        if body.get("base") == "last":
            last_dir = RUNS / load_state().get("last_run", "_none_")
            if (last_dir / "meta.json").exists():
                lm = read_meta(last_dir)
                lv = lm.get("version", 0)
                if meta["mode"] == "docx" and lm.get("mode") == "docx" and (last_dir / f"tailored_v{lv}.docx").exists():
                    shutil.copy(last_dir / f"tailored_v{lv}.docx", run_dir / "start.docx")
                    meta["start_docx"] = "start.docx"
                elif (last_dir / f"tailored_v{lv}.txt").exists():
                    shutil.copy(last_dir / f"tailored_v{lv}.txt", run_dir / "base_cv.txt")
        write_meta(run_dir, meta)
        opts = body.get("options") or {}
        self.send_json({"job_id": start_job(tailor_worker, run_dir, opts), "run_id": run_id})

    def start_refine(self, body):
        run_dir = RUNS / safe_name(body.get("run_id", ""), 60)
        instruction = (body.get("instruction") or "").strip()
        if not (run_dir / "meta.json").exists():
            raise ValueError("Unknown run")
        if not instruction:
            raise ValueError("Write what you want changed.")
        opts = dict(read_meta(run_dir).get("opts") or {})
        opts.update({k: v for k, v in (body.get("options") or {}).items() if k == "model"})
        self.send_json({"job_id": start_job(tailor_worker, run_dir, opts, instruction)})

    def start_kit(self, body):
        run_dir = RUNS / safe_name(body.get("run_id", ""), 60)
        if not (run_dir / "meta.json").exists():
            raise ValueError("Unknown run")
        self.send_json({"job_id": start_job(kit_worker, run_dir, (body.get("options") or {}).get("model", ""))})


def migrate_runs():
    for d in RUNS.iterdir():
        try:
            m = read_meta(d)
            if m.get("version") and "mode" in m and not app_folder_for_run(d.name):
                sync_app(d.name)
        except Exception:
            traceback.print_exc()


class Server(ThreadingHTTPServer):
    daemon_threads = True           # one thread per request: a slow AI call never blocks page loads
    request_queue_size = 64         # room for bursts of polling requests (the default backlog is 5)


def main():
    migrate_runs()
    if JOB_SCOUT:          # background job checking only runs when job search is switched on
        SCOUT.start()
    if not (engine.claude_exe() or any(p["available"] for p in engine.providers_status())):
        raise SystemExit("No AI available: install/log in to the claude CLI or add an API key to .env (see .env.example).")
    server = Server(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"Atelier running at {url}  (Ctrl+C to stop)")
    if not os.environ.get("CV_TAILOR_NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
