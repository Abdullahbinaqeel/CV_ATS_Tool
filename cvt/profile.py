"""Candidate knowledge profile: CV + GitHub + portfolio + LinkedIn text + notes -> skill evidence map.

Files (profile/, git-ignored):
  sources.json   what the user entered (GitHub user, portfolio URL, LinkedIn text, notes)
  raw/           what was gathered (github.json, portfolio.txt) - kept for checking
  profile.json   the AI-built profile (skills with evidence, projects, highlights, gaps) + version
  summary.md     compact text version used for screening and tailoring
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin, urlparse

from . import engine
from .jobfetch import UA, html_to_text, http_get

GH_API = "https://api.github.com"
MAX_REPOS = 40
README_CHARS = 1800
PORTFOLIO_PAGES = 8


class Profile:
    def __init__(self, folder: Path):
        self.dir = folder
        (folder / "raw").mkdir(parents=True, exist_ok=True)

    # ---- files
    def sources(self) -> dict:
        try:
            return json.loads((self.dir / "sources.json").read_text(encoding="utf-8"))
        except Exception:
            return {"github": "", "portfolio": "", "linkedin_text": "", "notes": "", "sites": []}

    def save_sources(self, src: dict):
        cur = self.sources()
        for k in ("github", "portfolio", "linkedin_text", "notes"):
            if k in src:
                cur[k] = (src.get(k) or "").strip()
        if "sites" in src:            # extra websites (blog, Kaggle, Behance, publications...): up to 8, no duplicates
            seen, sites = set(), []
            for u in src.get("sites") or []:
                u = str(u or "").strip()
                if u and u.lower() not in seen and u.lower() != cur.get("portfolio", "").lower():
                    seen.add(u.lower()); sites.append(u[:300])
            cur["sites"] = sites[:8]
        cur["github"] = re.sub(r"^(https?://)?(www\.)?github\.com/", "", cur.get("github", "")).strip("/ ")
        (self.dir / "sources.json").write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")
        return cur

    def data(self):
        try:
            return json.loads((self.dir / "profile.json").read_text(encoding="utf-8"))
        except Exception:
            return None

    def summary_md(self) -> str:
        f = self.dir / "summary.md"
        return f.read_text(encoding="utf-8") if f.exists() else ""

    def version(self) -> str:
        d = self.data()
        return d.get("version", "") if d else ""

    # ---- gathering
    def gather_github(self, user: str, log=print) -> list:
        if not user:
            return []
        headers = {"User-Agent": "cv-tailor", "Accept": "application/vnd.github+json"}
        if os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
        req = urllib.request.Request(f"{GH_API}/users/{user}/repos?per_page=100&sort=pushed&type=owner", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                repos = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub said {e.code} for user '{user}'. Check the username"
                               + (" or add GITHUB_TOKEN to .env (rate limit)." if e.code == 403 else "."))
        out = []
        for repo in [r for r in repos if not r.get("fork") and not r.get("archived")][:MAX_REPOS]:
            log(f"Reading GitHub: {repo['name']}")
            readme = ""
            for name in ("README.md", "readme.md", "Readme.md", "README.MD", "README"):
                url = f"https://raw.githubusercontent.com/{user}/{repo['name']}/{repo.get('default_branch') or 'main'}/{name}"
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
                        readme = r.read().decode("utf-8", "replace")
                    break
                except Exception:
                    continue
            readme = re.sub(r"!\[[^\]]*\]\([^)]*\)|<img[^>]*>|<[^>]+>", " ", readme)       # drop images / html
            readme = re.sub(r"\n\s*\n+", "\n\n", readme).strip()[:README_CHARS]
            out.append({"name": repo["name"], "url": repo["html_url"], "description": repo.get("description") or "",
                        "language": repo.get("language") or "", "topics": repo.get("topics") or [],
                        "stars": repo.get("stargazers_count", 0), "pushed": (repo.get("pushed_at") or "")[:10],
                        "homepage": repo.get("homepage") or "", "readme": readme})
        return out

    def gather_portfolio(self, url: str, log=print, max_pages: int = PORTFOLIO_PAGES, label="portfolio") -> str:
        if not url:
            return ""
        if not url.startswith("http"):
            url = "https://" + url
        host = urlparse(url).netloc
        seen, queue, texts = set(), [url], []
        while queue and len(seen) < max_pages:
            u = queue.pop(0).split("#")[0].rstrip("/") or url
            if u in seen:
                continue
            seen.add(u)
            log(f"Reading {label}: {u}")
            try:
                page = http_get(u)
            except Exception as exc:
                texts.append(f"[could not open {u}: {exc}]")
                continue
            meta = " ".join(re.findall(r'(?is)<meta[^>]+(?:name|property)="(?:description|og:description)"[^>]+content="([^"]*)"', page))
            body = re.search(r"(?is)<body\b.*?</body>", page)
            txt = html_to_text(body.group(0) if body else page)
            if len(txt) < 300:      # client-rendered page: pull strings from embedded JSON as a fallback
                txt += "\n" + " ".join(s for s in re.findall(r'"(?:children|text|description|title)":"([^"]{20,400})"', page))
            texts.append(f"=== {u}\n{meta}\n{txt[:6000]}")
            for href in re.findall(r'href="([^"#]+)"', page):
                full = urljoin(u + "/", href)
                pu = urlparse(full)
                if pu.netloc == host and not re.search(r"\.(png|jpe?g|svg|pdf|css|js|ico|webp|xml|json)$", pu.path, re.I):
                    if full.split("#")[0].rstrip("/") not in seen:
                        queue.append(full)
        return "\n\n".join(texts)[:30000]

    # ---- build
    def build(self, cv_text: str, model: str, workdir: Path, log=print) -> dict:
        src = self.sources()
        repos = self.gather_github(src.get("github", ""), log)
        (self.dir / "raw" / "github.json").write_text(json.dumps(repos, indent=2, ensure_ascii=False), encoding="utf-8")
        portfolio = self.gather_portfolio(src.get("portfolio", ""), log)
        (self.dir / "raw" / "portfolio.txt").write_text(portfolio, encoding="utf-8")
        sites = "\n\n".join(t for t in (self.gather_portfolio(u, log, max_pages=3, label="website")[:8000]
                                       for u in (src.get("sites") or [])[:8]) if t)
        (self.dir / "raw" / "sites.txt").write_text(sites, encoding="utf-8")
        gh_text = "\n\n".join(
            f"### {r['name']} ({r['url']})  lang={r['language']} stars={r['stars']} pushed={r['pushed']} topics={','.join(r['topics'])}\n"
            f"{r['description']}\n{r['readme']}" for r in repos)
        parts = [f"TODAY: {engine.today()}",
                 "<cv>\n" + (cv_text or "(no CV uploaded)") + "\n</cv>",
                 "<github>\n" + (gh_text or "(none)") + "\n</github>",
                 "<portfolio>\n" + (portfolio or "(none)") + "\n</portfolio>",
                 "<other_websites>  (extra pages the candidate added: use ONLY what is about this candidate and "
                 "strengthens the profile with real evidence; ignore anything unrelated, unverifiable or unflattering)\n"
                 + (sites or "(none)") + "\n</other_websites>",
                 "<linkedin_profile_text>\n" + (src.get("linkedin_text") or "(none)") + "\n</linkedin_profile_text>",
                 "<candidate_notes>  (true facts the candidate added)\n" + (src.get("notes") or "(none)") + "\n</candidate_notes>",
                 "Return the JSON now."]
        log("AI is building your skill evidence map (1-3 minutes)...")
        engines = engine.chain(model, extra=("sonnet", "nemotron", "openai", "gemini", "anthropic", "groq"))

        def check(d):
            if not isinstance(d.get("skills"), list) or not d["skills"]:
                raise ValueError("no skills")
        data, used = engine.call_chain(engines, engine.PROFILE_SYSTEM, "\n\n".join(parts), engine.PROFILE_SCHEMA,
                                       workdir, tag="profile", timeout=600, validate=check)
        data["version"] = time.strftime("%Y%m%d-%H%M%S")
        data["cv_hash"] = cv_hash(cv_text)
        data["engine"] = engine.engine_label(used)
        data["sources"] = {"github": src.get("github"), "portfolio": src.get("portfolio"),
                           "repos": len(repos), "portfolio_chars": len(portfolio),
                           "sites": len(src.get("sites") or []),
                           "linkedin": bool(src.get("linkedin_text")), "notes": bool(src.get("notes"))}
        (self.dir / "profile.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        (self.dir / "summary.md").write_text(to_markdown(data), encoding="utf-8")
        return data


def cv_hash(text: str) -> str:
    import hashlib
    return hashlib.sha1(re.sub(r"\s+", " ", text or "").strip().encode("utf-8")).hexdigest()[:16]


def to_markdown(p: dict) -> str:
    """Compact text version (about 1-2k tokens) for prompts."""
    out = [f"Headline: {p.get('headline', '')}",
           f"Professional experience: {p.get('years_experience')} years ({p.get('years_calc', '')})",
           f"Summary: {p.get('summary', '')}",
           "Fits roles: " + ", ".join(p.get("target_roles") or []), "", "Skills (level; evidence):"]
    order = {"professional": 0, "project": 1, "familiar": 2}
    for s in sorted(p.get("skills") or [], key=lambda s: order.get(s.get("level"), 3)):
        ev = "; ".join(f"{e.get('source')}: {e.get('ref')}" for e in (s.get("evidence") or [])[:3])
        out.append(f"- {s.get('skill')} ({s.get('level')}; {ev})")
    out += ["", "Projects:"]
    for pr in p.get("projects") or []:
        out.append(f"- {pr.get('name')} [{pr.get('source')}{' ' + pr['url'] if pr.get('url') else ''}]: {pr.get('what')} "
                   f"Stack: {', '.join(pr.get('stack') or [])}")
    if p.get("highlights"):
        out += ["", "Highlights:"] + [f"- {h}" for h in p["highlights"]]
    return "\n".join(out)
