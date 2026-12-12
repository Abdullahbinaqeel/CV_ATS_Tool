"""Fetch a job description from a link (LinkedIn guest endpoint, JSON-LD JobPosting, or page text)."""
import html
import json
import re
import time
from urllib.parse import urlparse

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
        posted = applicants = ""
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
            posted = _first(re.search(r'(?is)posted-time-ago__text[^>]*>(.*?)</span>', page))
            applicants = _first(re.search(r'(?is)num-applicants__caption[^>]*>(.*?)</(?:span|figcaption)>', page))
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
                posted = str(job.get("datePosted") or "")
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
                company, location, extra, posted = "", "", [], ""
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
    out = {"title": title, "company": company, "location": location, "source": source, "url": url, "text": text.strip(),
           "posted_label": posted}
    if "linkedin.com" in host:
        out["applicants_label"] = applicants
    return out
