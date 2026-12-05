"""CV Tailor - local web app that tailors a CV to a job description using Claude Code.

Run:  python app.py   (then open http://localhost:8765)
Needs: Python 3.10+, PyMuPDF (fitz), python-docx, and the `claude` CLI logged in and/or NVIDIA_API_KEY in .env.
"""
import base64
import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
RUNS = ROOT / "runs"
RUNS.mkdir(exist_ok=True)
CACHE = ROOT / "cache"          # saved CV + last run (personal data, git-ignored)
CACHE.mkdir(exist_ok=True)
STATE_FILE = CACHE / "state.json"


def load_env():
    """Load KEY=VALUE lines from .env next to app.py (real environment variables win)."""
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
NVIDIA_MODEL = os.environ.get("NVIDIA_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
PORT = int(os.environ.get("CV_TAILOR_PORT", "8765"))
CLAUDE_TIMEOUT = 600  # seconds

JOBS = {}  # id -> {"status", "step", "error", "result"}
JOBS_LOCK = threading.Lock()

# --------------------------------------------------------------------------- text extraction

def extract_text(name: str, data: bytes) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF
        with fitz.open(stream=data, filetype="pdf") as doc:
            return "\n".join(page.get_text("text") for page in doc).strip()
    if ext == ".docx":
        import docx
        d = docx.Document(io.BytesIO(data))
        lines = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                lines.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(lines).strip()
    if ext in (".txt", ".md", ""):
        return data.decode("utf-8", errors="replace").strip()
    raise ValueError(f"Unsupported file type: {ext} (use PDF, DOCX, TXT or MD)")

# --------------------------------------------------------------------------- Claude Code call

SCHEMA = {
    "type": "object",
    "required": ["job_title", "company", "fit_score", "fit_verdict", "fit_summary", "candidate_years", "strengths",
                 "red_flags", "keywords", "match_before", "match_after", "cv", "changes", "suggestions"],
    "properties": {
        "job_title": {"type": "string"},
        "company": {"type": "string", "description": "Company name, or empty string if the JD does not name it"},
        "fit_score": {"type": "integer", "description": "0-100 how relevant the candidate is for this job overall"},
        "fit_verdict": {"type": "string", "enum": ["strong", "good", "partial", "weak"]},
        "fit_summary": {"type": "string", "description": "2-3 plain sentences on overall fit"},
        "candidate_years": {"type": "string", "description": "Professional experience computed from CV dates, with the calculation"},
        "strengths": {"type": "array", "items": {"type": "string"}, "description": "3-5 strongest reasons the candidate fits"},
        "red_flags": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["severity", "area", "requirement", "candidate", "advice"],
                "properties": {
                    "severity": {"type": "string", "enum": ["critical", "warning"]},
                    "area": {"type": "string", "enum": ["experience", "education", "certification", "location", "work_authorization",
                                                         "language", "seniority", "skills", "other"]},
                    "requirement": {"type": "string", "description": "What the job asks for (quote it)"},
                    "candidate": {"type": "string", "description": "What the CV actually shows"},
                    "advice": {"type": "string", "description": "How to handle it (cover letter, interview) or whether to still apply"},
                },
            },
        },
        "match_before": {"type": "integer", "description": "0-100 estimated keyword match of ORIGINAL CV"},
        "match_after": {"type": "integer", "description": "0-100 estimated keyword match of TAILORED CV"},
        "keywords": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["term", "category", "importance", "status", "note"],
                "properties": {
                    "term": {"type": "string", "description": "Exact wording as it appears in the JD"},
                    "category": {"type": "string", "enum": ["hard_skill", "tool", "domain", "qualification", "responsibility", "soft_skill"]},
                    "importance": {"type": "string", "enum": ["high", "medium", "low"]},
                    "status": {"type": "string", "enum": ["already_present", "added", "missing"]},
                    "note": {"type": "string", "description": "Where it was placed, or why it could not be added truthfully"},
                },
            },
        },
        "cv": {
            "type": "object",
            "required": ["name", "headline", "contact", "sections"],
            "properties": {
                "name": {"type": "string"},
                "headline": {"type": "string"},
                "contact": {"type": "array", "items": {"type": "string"}},
                "sections": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["title", "style"],
                        "properties": {
                            "title": {"type": "string"},
                            "style": {"type": "string", "enum": ["paragraph", "entries", "inline"],
                                      "description": "paragraph = summary text; entries = jobs/projects/education; inline = 'Label: items' lines such as skills"},
                            "paragraphs": {"type": "array", "items": {"type": "string"}},
                            "entries": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "heading": {"type": "string"},
                                        "subheading": {"type": "string"},
                                        "date": {"type": "string"},
                                        "text": {"type": "string"},
                                        "bullets": {"type": "array", "items": {"type": "string"}},
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["section", "what", "why"],
                "properties": {"section": {"type": "string"}, "what": {"type": "string"}, "why": {"type": "string"}},
            },
        },
        "suggestions": {"type": "array", "items": {"type": "string"},
                        "description": "Missing keywords the candidate could add ONLY if true for them, with a sample line"},
    },
}

SYSTEM_PROMPT = """You are an expert technical recruiter and ATS (applicant tracking system) resume writer.
You tailor a candidate's CV to a specific job description. You output ONLY the structured JSON requested.

STEP 0 - Job fit check (be honest, this protects the candidate's time):
- Compute the candidate's professional experience from the CV dates up to TODAY (date given in the message). Count overlapping roles once. Do not count education; count internships/research only as "related", and say so.
- Compare against every hard requirement in the JD: years of experience, degree/field, certifications/licences, location/on-site/relocation, visa/work authorisation/citizenship, security clearance, languages, seniority or people-management, and must-have technologies with no evidence.
- red_flags: "critical" when a stated required item is clearly not met (e.g. JD says 3+ years, CV shows about 1.5 years). "warning" when it is a preferred item, partly met, or unclear from the CV (e.g. JD needs on-site in Berlin, CV location is Lahore). Quote the requirement, state what the CV shows, give practical advice. Empty list if none.
- fit_score: 0-100 overall relevance (skills, level, domain, red flags), separate from keyword match. fit_verdict: strong >= 80, good 65-79, partial 45-64, weak < 45.
- Never hide or soften red flags in the CV itself, and never change dates to close a gap.

STEP 1 - Keyword extraction from the job description:
- Pull 15-35 keywords: hard skills, tools/technologies, domain terms, qualifications/certifications, key responsibilities, and a few soft skills.
- Use the JD's exact wording (ATS systems match literally). Where useful, keep acronym and full form together, e.g. "Retrieval-Augmented Generation (RAG)".
- Rate importance: high = required / repeated / in the title; medium = preferred; low = nice-to-have.

STEP 2 - Tailor the CV, truthfully:
- NEVER invent employers, job titles, dates, degrees, certifications, metrics, or skills the CV gives no evidence of. This is the most important rule.
- A keyword may be ADDED when the CV already shows the underlying evidence (e.g. CV says "Postgres", JD says "PostgreSQL"; CV describes building chatbots with retrieval, JD says "RAG"). Mark it "added" and say where.
- If there is no evidence, mark it "missing", do not put it in the CV, and add a suggestion the candidate can use only if it is true for them.
- Mark keywords the CV already contains with the same meaning as "already_present".
- Rewrite the summary for this role (mirror the JD's job title in the headline if the candidate's background honestly fits).
- Rephrase bullets so JD keywords appear naturally; lead with strong action verbs; keep every number and metric from the original.
- Reorder bullets within each role, and skills within each group, so the most relevant come first. Reorder sections if it helps (e.g. Skills higher for technical roles).
- Keep all roles, employers, dates, education and contact details exactly as given. You may trim weak, irrelevant bullets to meet the page target, never whole jobs.
- No keyword stuffing: each keyword at most 2-3 times across the CV, always inside a meaningful sentence or the skills list.
- Keep the candidate's spelling variant (US/UK) and voice. Plain text only in fields - no markdown, no emojis.

STEP 3 - Report:
- match_before / match_after: honest 0-100 estimate of weighted keyword coverage.
- changes: the meaningful edits you made, each with a short reason.
"""


def build_prompt(cv_text: str, jd_text: str, opts: dict, base_text: str | None = None) -> str:
    pages = opts.get("pages") or "2"
    extra = (opts.get("notes") or "").strip()
    parts = [
        f"Today is {time.strftime('%d %B %Y')}.",
        f"Target length: {pages} page(s) when printed on A4.",
        f"Extra instructions from the candidate: {extra}" if extra else "",
        "<job_description>\n" + jd_text + "\n</job_description>",
        "<original_cv>\n" + cv_text + "\n</original_cv>",
        ("Start from this previously tailored version of the CV (keep its improvements where they still fit this job), "
         "but fact-check everything against <original_cv>:\n<current_cv>\n" + base_text + "\n</current_cv>") if base_text else "",
        "Tailor the CV now and return the JSON.",
    ]
    return "\n\n".join(p for p in parts if p)


def build_refine_prompt(prev: dict, jd_text: str, cv_text: str, instruction: str) -> str:
    return "\n\n".join([
        f"Today is {time.strftime('%d %B %Y')}.",
        "Here is a CV you already tailored (JSON), the job description, and the ORIGINAL CV for fact-checking.",
        "Apply the candidate's change request and return the full updated JSON (same schema). "
        "All truthfulness rules still apply - check facts against the original CV. Update keywords/changes/scores/fit/red flags to match.",
        "<change_request>\n" + instruction + "\n</change_request>",
        "<job_description>\n" + jd_text + "\n</job_description>",
        "<original_cv>\n" + cv_text + "\n</original_cv>",
        "<current_tailored_json>\n" + json.dumps(prev, ensure_ascii=False) + "\n</current_tailored_json>",
    ])


def claude_exe() -> str:
    exe = shutil.which("claude") or shutil.which("claude.exe") or shutil.which("claude.cmd")
    if not exe:
        raise RuntimeError("The `claude` CLI was not found on PATH. Install Claude Code and run `claude` once to log in.")
    return exe


def parse_json_text(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Claude did not return JSON")
    return json.loads(text[start:end + 1])


def run_claude(prompt: str, model: str | None, workdir: Path) -> dict:
    cmd = [
        claude_exe(), "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA),
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",
        "--no-session-persistence",
    ]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(
        cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(workdir), timeout=CLAUDE_TIMEOUT,
    )
    (workdir / "claude_raw.txt").write_text(proc.stdout + "\n\n--- stderr ---\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 and not proc.stdout.strip():
        raise RuntimeError(f"claude exited with code {proc.returncode}: {proc.stderr.strip()[:800]}")
    envelope = parse_json_text(proc.stdout)
    if envelope.get("is_error"):
        raise RuntimeError(f"Claude Code error: {envelope.get('result') or envelope}")
    if isinstance(envelope.get("structured_output"), dict):
        return envelope["structured_output"]
    if "cv" in envelope and "keywords" in envelope:
        return envelope
    result = envelope.get("result", "")
    if isinstance(result, dict):
        return result
    return parse_json_text(result)

def run_nemotron(prompt: str, workdir: Path) -> dict:
    import urllib.error
    import urllib.request
    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        raise RuntimeError("NVIDIA_API_KEY is not set. Put it in the .env file next to app.py.")
    base = os.environ.get("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
    system = SYSTEM_PROMPT + "\nReturn ONE JSON object that matches this JSON Schema exactly (all required fields):\n" + json.dumps(SCHEMA)
    body = {
        "model": NVIDIA_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0.4,
        "max_tokens": 16000,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(base + "/chat/completions", json.dumps(body).encode("utf-8"),
                                 {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=CLAUDE_TIMEOUT) as r:
            raw = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"NVIDIA API error {e.code}: {e.read().decode('utf-8', 'replace')[:500]}")
    (workdir / "nemotron_raw.txt").write_text(raw, encoding="utf-8")
    content = json.loads(raw)["choices"][0]["message"].get("content") or ""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S)
    return parse_json_text(content)


def run_engine(prompt: str, opts: dict, workdir: Path) -> dict:
    if opts.get("engine") == "nemotron":
        data = run_nemotron(prompt, workdir)
    else:
        data = run_claude(prompt, opts.get("model") or None, workdir)
    for k, default in (("keywords", []), ("changes", []), ("suggestions", []), ("job_title", ""), ("company", ""),
                       ("match_before", 0), ("match_after", 0), ("fit_score", 0), ("fit_verdict", "partial"),
                       ("fit_summary", ""), ("candidate_years", ""), ("strengths", []), ("red_flags", [])):
        data.setdefault(k, default)
    if not isinstance(data.get("cv"), dict) or not data["cv"].get("sections"):
        raise RuntimeError("The model returned an incomplete CV. Try again or switch engine.")
    return data


# --------------------------------------------------------------------------- job link fetching

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def http_get(url: str, tries: int = 3) -> str:
    import urllib.error
    for i in range(tries):
        try:
            return _http_get(url)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def _http_get(url: str) -> str:
    import gzip
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*",
                                               "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=25) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        charset = r.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def html_to_text(fragment: str) -> str:
    t = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header|form)\b.*?</\1>", " ", fragment)
    t = re.sub(r"(?i)<li[^>]*>", "\n- ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|ul|ol|section)>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    t = html.unescape(t).replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n\n", "\n".join(l.strip() for l in t.splitlines()))
    return t.strip()


def _first(m):
    return html_to_text(m.group(1)) if m else ""


def _jsonld_job(page: str):
    for block in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page):
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
                continue
            if not isinstance(d, dict):
                continue
            if "@graph" in d:
                stack.extend(d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]])
            t = d.get("@type")
            if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                return d
    return None


def _ld_location(job: dict) -> str:
    locs = job.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    out = []
    for l in locs:
        a = (l or {}).get("address") or {}
        if isinstance(a, dict):
            out.append(", ".join(x for x in (a.get("addressLocality"), a.get("addressRegion"), a.get("addressCountry"))
                                 if isinstance(x, str) and x))
    if job.get("jobLocationType"):
        out.append(str(job["jobLocationType"]))
    return "; ".join(o for o in out if o)


def fetch_job(url: str) -> dict:
    url = (url or "").strip()
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("Paste a full job link starting with https://")
    host = u.netloc.lower()
    try:
        if "linkedin.com" in host:
            m = re.search(r"currentJobId=(\d+)", url) or re.search(r"/jobs/view/(?:[^/?#]*?-)?(\d{6,})", url) \
                or re.search(r"(\d{8,})", u.path)
            if not m:
                raise ValueError("Could not find the job id in that LinkedIn link. Open the job and copy its link.")
            page = http_get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}")
            title = _first(re.search(r'(?is)<h2[^>]*top-card-layout__title[^>]*>(.*?)</h2>', page))
            company = _first(re.search(r'(?is)topcard__org-name-link[^>]*>(.*?)</a>', page))
            location = _first(re.search(r'(?is)topcard__flavor topcard__flavor--bullet[^>]*>(.*?)</span>', page))
            desc = _first(re.search(r'(?is)show-more-less-html__markup[^>]*>(.*?)</div>', page))
            criteria = re.findall(r'(?is)description__job-criteria-subheader[^>]*>(.*?)</h3>.*?'
                                  r'description__job-criteria-text[^>]*>(.*?)</span>', page)
            extra = [f"{html_to_text(a)}: {html_to_text(b)}" for a, b in criteria]
            source = "LinkedIn"
        else:
            page = http_get(url)
            job = _jsonld_job(page)
            if job:
                org = job.get("hiringOrganization") or {}
                title = html_to_text(str(job.get("title") or ""))
                company = org.get("name", "") if isinstance(org, dict) else str(org)
                location = _ld_location(job)
                desc = html_to_text(str(job.get("description") or ""))
                extra = []
                for key, lbl in (("employmentType", "Employment type"), ("experienceRequirements", "Experience"),
                                 ("educationRequirements", "Education"), ("qualifications", "Qualifications"),
                                 ("skills", "Skills")):
                    v = job.get(key)
                    if v:
                        v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                        extra.append(f"{lbl}: {html_to_text(v)[:500]}")
            else:
                title = _first(re.search(r'(?is)<meta[^>]+property="og:title"[^>]+content="([^"]*)"', page)) \
                    or _first(re.search(r"(?is)<title>(.*?)</title>", page))
                company, location, extra = "", "", []
                main = re.search(r"(?is)<main\b.*?</main>", page) or re.search(r"(?is)<body\b.*?</body>", page)
                desc = html_to_text(main.group(0) if main else page)
            source = host.removeprefix("www.")
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Could not open that page ({exc}). The site may block automatic access - paste the job text instead.")
    if len(desc) < 200:
        raise RuntimeError("That page did not show a job description (it may need a login or block bots). "
                           "Paste the job text instead.")
    desc = desc[:20000]
    head = [x for x in (f"Job title: {title}" if title else "", f"Company: {company}" if company else "",
                        f"Location: {location}" if location else "") if x]
    text = "\n".join(head + extra) + "\n\n" + desc
    return {"title": title, "company": company, "location": location, "source": source, "url": url, "text": text.strip()}

# --------------------------------------------------------------------------- cache (saved CV + last run)

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(**kw):
    st = load_state()
    st.update(kw)
    STATE_FILE.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")


def cv_to_text(data: dict) -> str:
    cv = data.get("cv", {})
    lines = [cv.get("name", ""), cv.get("headline", ""), " | ".join(cv.get("contact") or []), ""]
    for sec in cv.get("sections", []):
        lines.append(sec.get("title", "").upper())
        lines += sec.get("paragraphs") or []
        for e in sec.get("entries") or []:
            head = " - ".join(x for x in (e.get("heading"), e.get("subheading")) if x)
            if e.get("date"):
                head += f" ({e['date']})"
            if head.strip():
                lines.append(head)
            if e.get("text"):
                lines.append(e["text"])
            lines += [f"- {b}" for b in e.get("bullets") or []]
        lines.append("")
    return "\n".join(lines).strip()


def last_payload():
    st = load_state()
    rid = st.get("last_run")
    if not rid or not (RUNS / rid / "meta.json").exists():
        return None
    meta = json.loads((RUNS / rid / "meta.json").read_text(encoding="utf-8"))
    v = meta.get("version", 0)
    rf = RUNS / rid / f"result_v{v}.json"
    if not v or not rf.exists():
        return None
    pay = job_payload(rid, v, json.loads(rf.read_text(encoding="utf-8")))
    pay["updated"] = meta.get("updated", "")
    pay["jd_text"] = (RUNS / rid / "jd.txt").read_text(encoding="utf-8")
    pay["jd_url"] = meta.get("jd_url", "")
    return pay

# --------------------------------------------------------------------------- rendering

CV_CSS = """
@page { size: A4; margin: 14mm 15mm; }
* { box-sizing: border-box; }
body { font-family: Calibri, 'Segoe UI', Arial, sans-serif; color: #1a1a1a; font-size: 10.5pt; line-height: 1.38; margin: 0; }
.page { max-width: 800px; margin: 0 auto; padding: 28px 34px; background: #fff; }
@media print { .page { padding: 0; max-width: none; } }
h1 { font-size: 22pt; margin: 0; letter-spacing: .2px; color: #111; }
.headline { font-size: 11.5pt; color: #2b4a7a; font-weight: 600; margin-top: 2px; }
.contact { font-size: 9.5pt; color: #444; margin-top: 4px; }
.contact span + span::before { content: " | "; color: #999; }
h2 { font-size: 11pt; text-transform: uppercase; letter-spacing: 1.2px; color: #2b4a7a; border-bottom: 1.4px solid #2b4a7a;
     padding-bottom: 2px; margin: 14px 0 6px; break-after: avoid; }
.entry { margin-bottom: 8px; break-inside: avoid; }
.row { display: flex; justify-content: space-between; gap: 12px; }
.eh { font-weight: 700; }
.date { color: #555; white-space: nowrap; font-size: 9.8pt; }
.sub { font-style: italic; color: #333; }
ul { margin: 3px 0 0; padding-left: 17px; }
li { margin: 1.5px 0; }
p { margin: 3px 0; }
.inline { margin: 2px 0; }
mark.kw-added { background: #c8f2d0; border-radius: 2px; padding: 0 1px; }
mark.kw-present { background: #dbe8ff; border-radius: 2px; padding: 0 1px; }
"""


def highlighter(keywords):
    """Return a function that wraps keyword occurrences in <mark> tags (on escaped text)."""
    terms = []
    for k in keywords or []:
        if k.get("status") not in ("added", "already_present"):
            continue
        cls = "kw-added" if k["status"] == "added" else "kw-present"
        for t in {k["term"], re.sub(r"\s*\(.*?\)\s*", " ", k["term"]).strip()}:
            if len(t) >= 2:
                terms.append((t, cls))
    terms.sort(key=lambda x: -len(x[0]))
    if not terms:
        return lambda s: html.escape(s)
    lookup = {t.lower(): c for t, c in terms}
    pattern = re.compile(r"(?<![\w])(" + "|".join(re.escape(html.escape(t)) for t, _ in terms) + r")(?![\w])", re.I)

    def apply(s: str) -> str:
        esc = html.escape(s)
        return pattern.sub(lambda m: f'<mark class="{lookup.get(html.unescape(m.group(1)).lower(), "kw-present")}">{m.group(1)}</mark>', esc)
    return apply


def split_label(e: dict):
    """Inline entry -> (label, text). Pulls a 'Label: ...' prefix out of the text when no heading is given."""
    head = (e.get("heading") or "").strip().rstrip(":")
    body = e.get("text") or ", ".join(e.get("bullets") or [])
    if not head:
        m = re.match(r"^([^:]{2,40}):\s+(.*)$", body, re.S)
        if m:
            head, body = m.group(1).strip(), m.group(2)
    return head, body


def render_html(data: dict, highlight: bool) -> str:
    cv = data["cv"]
    h = highlighter(data.get("keywords")) if highlight else html.escape
    out = ['<!DOCTYPE html><html><head><meta charset="utf-8"><title>',
           html.escape(cv.get("name", "CV")), "</title><style>", CV_CSS, '</style></head><body><div class="page">',
           f'<h1>{html.escape(cv.get("name", ""))}</h1>']
    if cv.get("headline"):
        out.append(f'<div class="headline">{h(cv["headline"])}</div>')
    if cv.get("contact"):
        out.append('<div class="contact">' + "".join(f"<span>{html.escape(c)}</span>" for c in cv["contact"]) + "</div>")
    for sec in cv.get("sections", []):
        out.append(f'<h2>{html.escape(sec.get("title", ""))}</h2>')
        style = sec.get("style", "entries")
        for p in sec.get("paragraphs") or []:
            out.append(f"<p>{h(p)}</p>")
        for e in sec.get("entries") or []:
            if style == "inline":
                head, body = split_label(e)
                label = f'<b>{html.escape(head)}:</b> ' if head else ""
                out.append(f'<div class="inline">{label}{h(body)}</div>')
                continue
            out.append('<div class="entry">')
            if e.get("heading") or e.get("date"):
                out.append(f'<div class="row"><span class="eh">{h(e.get("heading", ""))}</span>'
                           f'<span class="date">{html.escape(e.get("date", ""))}</span></div>')
            if e.get("subheading"):
                out.append(f'<div class="sub">{h(e["subheading"])}</div>')
            if e.get("text"):
                out.append(f"<p>{h(e['text'])}</p>")
            if e.get("bullets"):
                out.append("<ul>" + "".join(f"<li>{h(b)}</li>" for b in e["bullets"]) + "</ul>")
            out.append("</div>")
    out.append("</div></body></html>")
    return "".join(out)


def render_docx(data: dict, path: Path):
    import docx
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    cv = data["cv"]
    accent = RGBColor(0x2B, 0x4A, 0x7A)
    d = docx.Document()
    sec = d.sections[0]
    sec.page_height, sec.page_width = Mm(297), Mm(210)
    sec.left_margin = sec.right_margin = Mm(15)
    sec.top_margin = sec.bottom_margin = Mm(14)
    normal = d.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10.5)
    normal.paragraph_format.space_after = Pt(0)
    tab_pos = sec.page_width - sec.left_margin - sec.right_margin

    def para(space_before=0, space_after=0):
        p = d.add_paragraph()
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(space_before), Pt(space_after)
        return p

    def rule(p):
        pPr = p._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        b = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "8"), ("w:space", "1"), ("w:color", "2B4A7A")):
            b.set(qn(k), v)
        bdr.append(b)
        pPr.append(bdr)

    p = para()
    r = p.add_run(cv.get("name", ""))
    r.bold, r.font.size = True, Pt(22)
    if cv.get("headline"):
        r = para().add_run(cv["headline"])
        r.bold, r.font.color.rgb, r.font.size = True, accent, Pt(11.5)
    if cv.get("contact"):
        r = para(2).add_run("  |  ".join(cv["contact"]))
        r.font.size = Pt(9.5)

    for s in cv.get("sections", []):
        p = para(10, 4)
        r = p.add_run(s.get("title", "").upper())
        r.bold, r.font.color.rgb, r.font.size = True, accent, Pt(11)
        rule(p)
        for txt in s.get("paragraphs") or []:
            para(0, 2).add_run(txt)
        for e in s.get("entries") or []:
            if s.get("style") == "inline":
                p = para(0, 1)
                head, body = split_label(e)
                if head:
                    p.add_run(head + ": ").bold = True
                p.add_run(body)
                continue
            if e.get("heading") or e.get("date"):
                p = para(4)
                p.paragraph_format.tab_stops.add_tab_stop(tab_pos, WD_TAB_ALIGNMENT.RIGHT)
                p.add_run(e.get("heading", "")).bold = True
                if e.get("date"):
                    dr = p.add_run("\t" + e["date"])
                    dr.font.size, dr.font.color.rgb = Pt(9.8), RGBColor(0x55, 0x55, 0x55)
            if e.get("subheading"):
                para().add_run(e["subheading"]).italic = True
            if e.get("text"):
                para(1).add_run(e["text"])
            for b in e.get("bullets") or []:
                bp = d.add_paragraph(b, style="List Bullet")
                bp.paragraph_format.space_after = Pt(1)
    d.save(str(path))


def find_browser() -> str | None:
    for p in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ):
        if os.path.exists(p):
            return p
    return shutil.which("msedge") or shutil.which("chrome") or shutil.which("google-chrome") or shutil.which("chromium")


def render_pdf(html_path: Path, pdf_path: Path):
    browser = find_browser()
    if not browser:
        raise RuntimeError("No Edge/Chrome found for PDF export - use the DOCX or print the preview to PDF.")
    with tempfile.TemporaryDirectory() as prof:
        subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--user-data-dir={prof}", f"--print-to-pdf={pdf_path.resolve()}", html_path.resolve().as_uri()],
                       capture_output=True, timeout=90)
    if not pdf_path.exists():
        raise RuntimeError("PDF export failed")


def normalize(data: dict) -> dict:
    """Inline sections (skills) sometimes come back as paragraphs - turn them into label lines."""
    for sec in data.get("cv", {}).get("sections", []):
        if sec.get("style") == "inline" and sec.get("paragraphs"):
            sec["entries"] = [{"text": t} for t in sec.pop("paragraphs")] + (sec.get("entries") or [])
    return data


def write_outputs(job_dir: Path, data: dict, version: int):
    normalize(data)
    (job_dir / f"result_v{version}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    clean = job_dir / f"tailored_v{version}.html"
    clean.write_text(render_html(data, highlight=False), encoding="utf-8")
    (job_dir / f"preview_v{version}.html").write_text(render_html(data, highlight=True), encoding="utf-8")
    render_docx(data, job_dir / f"tailored_v{version}.docx")
    try:
        render_pdf(clean, job_dir / f"tailored_v{version}.pdf")
    except Exception as exc:  # PDF is optional
        (job_dir / "pdf_error.txt").write_text(str(exc), encoding="utf-8")

# --------------------------------------------------------------------------- jobs

def engine_name(opts: dict) -> str:
    return "Nemotron 3 Ultra" if opts.get("engine") == "nemotron" else "Claude Code"


def set_job(jid, **kw):
    with JOBS_LOCK:
        JOBS.setdefault(jid, {}).update(kw)


def tailor_worker(jid: str, job_dir: Path, opts: dict, refine: str | None = None):
    try:
        cv_text = (job_dir / "cv_original.txt").read_text(encoding="utf-8")
        jd_text = (job_dir / "jd.txt").read_text(encoding="utf-8")
        meta_path = job_dir / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {"version": 0}
        if refine:
            prev = json.loads((job_dir / f"result_v{meta['version']}.json").read_text(encoding="utf-8"))
            prompt = build_refine_prompt(prev, jd_text, cv_text, refine)
            set_job(jid, step=f"{engine_name(opts)} is applying your changes...")
        else:
            base_file = job_dir / "base_cv.txt"
            base_text = base_file.read_text(encoding="utf-8") if base_file.exists() else None
            prompt = build_prompt(cv_text, jd_text, opts, base_text)
            set_job(jid, step=f"{engine_name(opts)} is reading the job description and tailoring your CV...")
        data = run_engine(prompt, opts, job_dir)
        version = meta["version"] + 1
        set_job(jid, step="Building PDF and DOCX...")
        write_outputs(job_dir, data, version)
        meta.update(version=version, opts=opts, updated=time.strftime("%Y-%m-%d %H:%M:%S"))
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        save_state(last_run=job_dir.name)
        set_job(jid, status="done", step="Done", result=job_payload(job_dir.name, version, data))
    except Exception as exc:
        traceback.print_exc()
        set_job(jid, status="error", error=str(exc))


def job_payload(run_id: str, version: int, data: dict) -> dict:
    base = f"/runs/{run_id}"
    has_pdf = (RUNS / run_id / f"tailored_v{version}.pdf").exists()
    return {
        "run_id": run_id, "version": version, "data": data,
        "preview_url": f"{base}/preview_v{version}.html",
        "html_url": f"{base}/tailored_v{version}.html",
        "docx_url": f"{base}/tailored_v{version}.docx",
        "pdf_url": f"{base}/tailored_v{version}.pdf" if has_pdf else None,
    }

# --------------------------------------------------------------------------- HTTP server

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
        ".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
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

    def do_GET(self):
        url = urlparse(self.path)
        p = url.path
        if p in ("/", "/index.html"):
            return self.send_file(STATIC / "index.html")
        if p == "/api/state":
            st = load_state()
            cv = st.get("cv") or {}
            return self.send_json({
                "cv": {"name": cv.get("name"), "saved": cv.get("saved"), "chars": len(cv.get("text", ""))} if cv.get("text") else None,
                "last": last_payload(),
            })
        if p.startswith("/api/job/"):
            jid = p.rsplit("/", 1)[-1]
            with JOBS_LOCK:
                job = dict(JOBS.get(jid) or {})
            return self.send_json(job or {"status": "error", "error": "unknown job"}, 200 if job else 404)
        if p.startswith("/runs/"):
            rel = Path(p[len("/runs/"):])
            target = (RUNS / rel).resolve()
            if RUNS.resolve() not in target.parents:
                return self.send_error(403)
            dl = None
            if "download=1" in (url.query or ""):
                meta = {}
                mp = target.parent / "meta.json"
                if mp.exists():
                    meta = json.loads(mp.read_text(encoding="utf-8"))
                dl = (meta.get("download_base") or "Tailored_CV") + target.suffix
            return self.send_file(target, dl)
        self.send_error(404)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_POST(self):
        try:
            body = self.read_json()
            if self.path == "/api/tailor":
                return self.start_tailor(body)
            if self.path == "/api/refine":
                return self.start_refine(body)
            if self.path == "/api/fetch-job":
                return self.send_json(fetch_job(body.get("url", "")))
            if self.path == "/api/clear-cache":
                if body.get("what") == "all":
                    STATE_FILE.unlink(missing_ok=True)
                else:
                    save_state(cv=None)
                return self.send_json({"ok": True})
            self.send_error(404)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, 400)

    def start_tailor(self, body):
        cv_text = (body.get("cv_text") or "").strip()
        cv_name = "Pasted CV text"
        if body.get("cv_file"):
            f = body["cv_file"]
            cv_text = extract_text(f["name"], base64.b64decode(f["b64"]))
            cv_name = f["name"]
        if cv_text:
            if len(cv_text) >= 50:
                save_state(cv={"name": cv_name, "text": cv_text, "saved": time.strftime("%Y-%m-%d %H:%M")})
        else:
            cv_text = (load_state().get("cv") or {}).get("text", "")
        base_text = None
        if body.get("base") == "last":
            last = last_payload()
            if last:
                base_text = cv_to_text(last["data"])
        jd_text = (body.get("jd_text") or "").strip()
        jd_url = (body.get("jd_url") or "").strip()
        if jd_url and len(jd_text) < 50:
            jd_text = fetch_job(jd_url)["text"]
        if body.get("jd_file"):
            f = body["jd_file"]
            jd_text = (jd_text + "\n\n" + extract_text(f["name"], base64.b64decode(f["b64"]))).strip()
        if len(cv_text) < 50:
            raise ValueError("No CV yet, or not enough text in it (is it a scanned image PDF?). Try DOCX or paste the text.")
        if len(jd_text) < 50:
            raise ValueError("Please paste or upload the job description.")
        run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        job_dir = RUNS / run_id
        job_dir.mkdir(parents=True)
        (job_dir / "cv_original.txt").write_text(cv_text, encoding="utf-8")
        (job_dir / "jd.txt").write_text(jd_text, encoding="utf-8")
        if base_text:
            (job_dir / "base_cv.txt").write_text(base_text, encoding="utf-8")
        opts = body.get("options") or {}
        first_line = next((l.strip() for l in cv_text.splitlines() if l.strip()), "CV")
        safe = re.sub(r"[^\w\- ]", "", first_line)[:40].strip().replace(" ", "_") or "CV"
        (job_dir / "meta.json").write_text(json.dumps({"version": 0, "download_base": f"{safe}_Tailored_CV", "jd_url": jd_url}), encoding="utf-8")
        jid = uuid.uuid4().hex
        set_job(jid, status="running", step="Starting...")
        threading.Thread(target=tailor_worker, args=(jid, job_dir, opts), daemon=True).start()
        self.send_json({"job_id": jid, "run_id": run_id})

    def start_refine(self, body):
        run_id = re.sub(r"[^\w\-]", "", body.get("run_id", ""))
        instruction = (body.get("instruction") or "").strip()
        job_dir = RUNS / run_id
        if not run_id or not job_dir.is_dir():
            raise ValueError("Unknown run")
        if not instruction:
            raise ValueError("Write what you want changed.")
        meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
        opts = dict(meta.get("opts") or {})
        opts.update({k: v for k, v in (body.get("options") or {}).items() if k in ("engine", "model")})
        jid = uuid.uuid4().hex
        set_job(jid, status="running", step="Starting...")
        threading.Thread(target=tailor_worker, args=(jid, job_dir, opts, instruction), daemon=True).start()
        self.send_json({"job_id": jid, "run_id": run_id})


def main():
    if not (shutil.which("claude") or os.environ.get("NVIDIA_API_KEY")):
        raise SystemExit("Neither the claude CLI nor NVIDIA_API_KEY is available.")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"CV Tailor running at {url}  (Ctrl+C to stop)")
    if not os.environ.get("CV_TAILOR_NO_BROWSER"):
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
