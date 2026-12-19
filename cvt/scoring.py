"""Real, reproducible scores. The AI only extracts keywords/requirements; the numbers are computed here.

- CV match (before/after): importance-weighted share of the job's keywords that literally appear in
  the CV text (what an ATS keyword filter sees). high=3, medium=2, low=1.
- Job fit: share of the job's requirements the candidate meets (required=2, preferred=1;
  met=1, partial=0.5, unmet=0). Rewording a CV cannot change this - only real experience can.
- ATS check: rule-based checks on the final file/text.
"""
import re
from pathlib import Path

WEIGHT = {"high": 3, "medium": 2, "low": 1}


def _norm(s: str) -> str:
    s = s.lower().replace("’", "'")
    s = re.sub(r"[‐-―\-/_]", " ", s)
    return re.sub(r"\s+", " ", s)


def _variants(k: dict) -> list:
    out = {k.get("term", "")}
    out.update(k.get("variants") or [])
    for t in list(out):
        m = re.match(r"^(.*?)\s*\((.*?)\)\s*$", t or "")
        if m:
            out.update([m.group(1), m.group(2)])
    return [v for v in out if v and len(v.strip()) >= 1]


def found(k: dict, text_norm: str) -> bool:
    for v in _variants(k):
        v = _norm(v).strip()
        if not v:
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(v) + r"(?![a-z0-9])", text_norm):
            return True
    return False


def keyword_match(keywords: list, text: str):
    tn = _norm(text)
    total = got = 0
    hits = []
    for k in keywords or []:
        w = WEIGHT.get(k.get("importance"), 1)
        total += w
        f = found(k, tn)
        hits.append(f)
        if f:
            got += w
    return (round(100 * got / total) if total else 0), hits


def job_fit(requirements: list):
    total = got = 0.0
    for r in requirements or []:
        w = 2 if r.get("kind") == "required" else 1
        total += w
        got += w * {"met": 1, "partial": 0.5}.get(r.get("status"), 0)
    if not total:
        return None
    return round(100 * got / total)


def verdict(score):
    if score is None:
        return "unknown"
    return "strong" if score >= 80 else "good" if score >= 65 else "partial" if score >= 45 else "weak"


_LEVEL = re.compile(r"^(senior|sr|junior|jr|lead|principal|staff|mid|mid level|associate)\s+")


def _title_key(s: str) -> str:
    return _LEVEL.sub("", _norm(s or "").strip(" .,"))


def drop_title_keywords(keywords: list, job_title: str) -> list:
    """The job title is what the role is called, not a skill: leave it out of keyword matching."""
    t = _title_key(job_title)
    if not t:
        return list(keywords or [])
    return [k for k in keywords or [] if all(_title_key(v) != t for v in [k.get("term", "")] + list(k.get("variants") or []))]


def score_result(data: dict, before_text: str, after_text: str, pages_before=None, pages_after=None) -> dict:
    """Fill data['scores'] and set every keyword's status from what is really in the texts."""
    data["keywords"] = kws = drop_title_keywords(data.get("keywords"), data.get("job_title"))
    mb, hb = keyword_match(kws, before_text)
    ma, ha = keyword_match(kws, after_text)
    for k, b, a in zip(kws, hb, ha):
        k["status"] = "already_present" if b else ("added" if a else "missing")
    fit = job_fit(data.get("requirements"))
    reqs = data.get("requirements") or []
    data["scores"] = {
        "match_before": mb, "match_after": ma,
        "fit": fit, "fit_verdict": verdict(fit),
        "req_met": sum(1 for r in reqs if r.get("status") == "met"),
        "req_partial": sum(1 for r in reqs if r.get("status") == "partial"),
        "req_total": len(reqs),
        "pages_before": pages_before, "pages_after": pages_after,
        "words_after": len(after_text.split()),
    }
    return data


# --------------------------------------------------------------------------- ATS check

HEADINGS = {
    "Experience": r"\b(experience|employment|work history|career history|professional background)\b",
    "Education": r"\b(education|academic|qualifications)\b",
    "Skills": r"\b(skills|technologies|technical|competencies|tech stack)\b",
}
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿-]")


def ats_check(text: str, docx_path: Path | None = None, pages_before=None, pages_after=None, keywords=None) -> list:
    checks = []

    def add(status, title, detail=""):
        checks.append({"status": status, "title": title, "detail": detail})

    head = "\n".join(text.splitlines()[:12])
    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    phone = re.search(r"\+?\d[\d\s().-]{7,}\d", text)
    linkedin = re.search(r"linkedin", text, re.I)
    header_text = ""
    if docx_path:
        import docx
        d = docx.Document(str(docx_path))
        for s in d.sections:
            for part in (s.header, s.footer):
                header_text += "\n".join(p.text for p in part.paragraphs)
    if email or re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", header_text):
        if not email:
            add("warn", "Email is only in the page header/footer", "Some ATS ignore headers. Put contact details in the main body.")
        else:
            add("ok", "Email address found")
    else:
        add("fail", "No email address found", "Add your email near your name.")
    add("ok" if phone else "warn", "Phone number found" if phone else "No phone number found")
    add("ok" if linkedin else "warn", "LinkedIn found" if linkedin else "No LinkedIn profile",
        "" if linkedin else "Recruiters expect a LinkedIn URL in the contact line.")

    lines = [l.strip() for l in text.splitlines() if 0 < len(l.strip()) <= 45]
    for name, pat in HEADINGS.items():
        ok = any(re.search(pat, l, re.I) for l in lines)
        add("ok" if ok else "warn", f"'{name}' section heading" + ("" if ok else " not found"),
            "" if ok else f"Use a standard heading like '{name}' so the ATS can file your details.")

    if docx_path:
        import docx
        d = docx.Document(str(docx_path))
        xml = d.element.xml
        if "txbxContent" in xml:
            add("warn", "Text boxes used", "Many ATS skip text inside text boxes. Keep key content in normal paragraphs.")
        if d.tables:
            add("warn", f"{len(d.tables)} table(s) used", "Some older ATS read tables out of order. Simple tables are usually fine.")
        if "<pic:pic" in xml:
            add("info", "Images/icons found", "ATS ignore images. Make sure no information is only in an image.")
        fonts = set(re.findall(r'w:ascii="([^"]+)"', xml))
        if len(fonts) > 3:
            add("warn", f"{len(fonts)} different fonts", "Stick to 1-2 fonts for a cleaner, more professional look.")

    if EMOJI.search(text):
        add("warn", "Emojis or icon characters found", "ATS may turn these into garbage characters.")
    if re.search(r"(^|\n)\s*[•\-–]?\s*(I|My)\s", text):
        add("warn", "First-person words (I / my) in bullets", "Start bullets with an action verb instead.")
    styles = set()
    if re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{4}\b", text):
        styles.add("Month YYYY")
    if re.search(r"\b\d{1,2}/\d{4}\b", text):
        styles.add("MM/YYYY")
    if len(styles) > 1:
        add("warn", "Mixed date formats", "Use one date format everywhere, e.g. 'May 2025 – Jun 2026'.")
    words = len(text.split())
    if words < 300:
        add("warn", f"Short CV ({words} words)", "Add more detail on achievements and impact.")
    elif words > 1100:
        add("warn", f"Long CV ({words} words)", "Recruiters skim. Cut older or less relevant detail.")
    else:
        add("ok", f"Good length ({words} words)")
    if pages_after:
        if pages_before and pages_after > pages_before:
            add("warn", f"Grew from {pages_before} to {pages_after} pages", "Ask the AI to shorten it so the layout stays the same.")
        elif pages_after > 2:
            add("warn", f"{pages_after} pages", "Keep it to 1-2 pages unless you are very senior.")
        else:
            add("ok", f"{pages_after} page(s)")
    if keywords:
        missing_high = [k["term"] for k in keywords if k.get("importance") == "high" and k.get("status") == "missing"]
        if missing_high:
            one = len(missing_high) == 1
            add("info", f"{len(missing_high)} important keyword{'' if one else 's'} not in your CV", ", ".join(missing_high[:8]) +
                (". Add it only if it is true for you." if one else ". Add them only if they are true for you."))
    return checks


# --------------------------------------------------------------------------- candidate instructions
_ASK_SKILL = re.compile(r"^(?:please\s+)?(?:highlight|emphasi[sz]e|feature|show(?:case)?|stress|mention|include|add)\s+"
                        r"(?:my\s+)?(.+?)(?:\s+(?:where|wherever|if|as)\b.*)?[.!]?$", re.I)


def asked_terms(asks: list) -> list:
    """(instruction, term) for short 'Highlight X' style asks, the ones code can check in the CV text."""
    out = []
    for a in asks:
        m = _ASK_SKILL.match(a.strip())
        if not m:
            continue
        term = m.group(1).strip(" .,'\"")
        if term and len(term.split()) <= 4 and not re.match(r"(?i)(more|measurable|my strongest|a |an |the )", term):
            out.append((a, term))
    return out


def _shows(term: str, text_low: str, variants=()) -> bool:
    for t in [term, *variants]:
        t = (t or "").strip().lower()
        if t and re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", text_low):
            return True
    return False


def _pick_report(ask: str, i: int, rep: list, n: int) -> dict:
    if len(rep) == n:
        return dict(rep[i])
    words = set(re.findall(r"[a-z0-9.+#]+", ask.lower()))
    best = max(rep, key=lambda r: len(words & set(re.findall(r"[a-z0-9.+#]+", str(r.get("instruction", "")).lower()))), default=None)
    if best and words & set(re.findall(r"[a-z0-9.+#]+", str(best.get("instruction", "")).lower())):
        return dict(best)
    return {"instruction": ask, "status": "not_done", "where": "Not reported by the AI."}


def check_instructions(data: dict, asks: list, after_text: str) -> list:
    """Line the AI's report up with the asks, verify 'Highlight X' asks against the CV text.
    Returns the terms that were asked for but don't show in the CV and the AI did not explain."""
    rep = [r for r in (data.get("instructions") or []) if isinstance(r, dict)]
    variants = {str(k.get("term", "")).lower(): k.get("variants") or [] for k in data.get("keywords") or []}
    low = (after_text or "").lower()
    terms = dict(asked_terms(asks))
    rows, missing = [], []
    for i, a in enumerate(asks):
        r = _pick_report(a, i, rep, len(asks))
        r["instruction"] = a
        r.setdefault("where", "")
        term = terms.get(a)
        if term is not None:
            if _shows(term, low, variants.get(term.lower(), [])):
                r["checked"] = True
                if r.get("status") == "not_done":
                    r["status"] = "done"
            else:
                r["checked"] = False
                if r.get("status") != "not_done":    # claimed done but it isn't in the CV
                    r["status"] = "not_done"
                    r["where"] = f"\"{term}\" does not appear in the tailored CV."
                    missing.append(term)
        rows.append(r)
    data["instructions"] = rows
    return missing
