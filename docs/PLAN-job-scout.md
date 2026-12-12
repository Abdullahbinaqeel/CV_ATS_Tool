# Job Scout: development plan

Status: phases 1-4 built 2026-12-13 (profile, screening pipeline, Chrome extension, inbox). Phase 5 (funnel dashboard,
follow-up reminders, gap report across jobs), batch tailoring and the 30-job calibration set are next.
Decisions: sites = LinkedIn, Indeed, Rozee.pk; filters shared between extension and app; screening = Groq,
tailoring/deep check = Claude, every engine selectable in both; GitHub abdullahbinaqeel + portfolio abdullahbinaqeel.xyz.

## 0. The real goal

The goal is not "more tailored CVs". It is more interview calls. A job search is a funnel:

```
jobs seen → jobs worth applying → applied early → CV passes ATS → recruiter says yes → interview → offer
```

At the moment we can't see where your funnel leaks. Every feature below either:
1. widens the top (finds more good jobs),
2. raises a conversion rate (better targeting, earlier applying, stronger CV, follow-up), or
3. **measures** the funnel so we know which of the two to fix.

Rules that never change:
- **Truthful.** Nothing goes into a CV without evidence from your profile.
- **Real numbers.** Scores are computed by code from evidence, never guessed by the AI.
- **You click Apply.** There is no auto-apply, which keeps your accounts safe and every application checked.
- **Local and private.** Data stays on this PC. Keys stay only in `.env`.

---

## 1. Architecture

```mermaid
flowchart LR
  subgraph Chrome
    EXT[Extension<br/>site adapters] -->|job URLs + page text| API
  end
  subgraph Local server :8765
    API[/api/scout/*/] --> Q[Job queue<br/>SQLite]
    Q --> S1[Stage 1: rule filter<br/>free, instant]
    S1 --> S2[Stage 2: fast AI screen<br/>Groq / Nemotron]
    S2 --> S3[Stage 3: deep fit<br/>Claude, top jobs only]
    PK[(Profile knowledge<br/>CV + GitHub + portfolio + prefs)] --> S2 & S3
    S3 --> INBOX[Job inbox]
  end
  INBOX --> UI[CV Tailor sidebar] --> T[Tailor CV + kit] --> APP[applications/ + outcome tracking]
```

### Storage: move job data to SQLite (`data/scout.db`)
JSON files are fine for a few runs, but not for hundreds of scanned jobs with states and dedupe. Tables:
- `jobs`: id, source, external_id, url, canonical_url, title, company, location, remote, posted_at, applicants, easy_apply, salary, text, text_hash, first_seen, last_seen, state
- `screens`: job_id, stage, engine, model, profile_version, fit, verdict, requirements_json, red_flags_json, reason, created_at
- `events`: job_id, type (seen/screened/tailored/applied/viewed/reply/interview/rejected/offer), at, note
- `profile_versions`: version, built_at, summary, sources_json

Existing `applications/<folder>/` stays as it is: it holds the files. SQLite holds the state.

Job states: `new → filtered_out | screening → screened → shortlisted | rejected_by_fit → tailored → applied → (interview | rejected | ghosted | offer)`.

---

## 2. Profile knowledge (Phase 1)

A new **Profile** page. Its sources are saved in `profile/` (git-ignored):

| Source | How it is read | What it gives |
|---|---|---|
| CV (.docx) | already cached | the baseline facts |
| GitHub username | GitHub REST API (public; optional token in `.env` for rate limits) | repos, languages, topics, READMEs, stars, last commit → **evidence of skills** |
| Portfolio URL | `jobfetch.html_to_text`, follows same-site links (cap of 10 pages) | project descriptions and outcomes |
| LinkedIn profile | you paste the text (LinkedIn blocks fetching) | headline, about, extra roles |
| Extra facts | a free-text box | things that are true but not in the CV (certificates, freelance work, numbers) |
| Preferences | form | target titles, seniority, locations, remote/hybrid/onsite, visa/relocation, minimum salary, company blocklist, must-avoid keywords, real years of experience |

**Build step**, run when you click "Refresh profile":
1. Gather everything into `profile/raw/`.
2. The AI builds a **skill evidence map**: `skill → [proof: CV line / repo / portfolio page]`. Skills with no proof are marked "claimed only".
3. Save a compact `profile/summary.md` (~1.5k tokens) plus `profile/evidence.json`, both versioned.

Screening uses the compact summary, so it is cheap and fast. Tailoring uses the evidence map, so it can **safely add skills proven by GitHub or portfolio** that are missing from the CV. This is the biggest truthful win: today, real skills that aren't written in the CV never get added.

Acceptance: profile builds in under 2 minutes, every evidence item links to its source, and rebuilding it doesn't duplicate anything.

---

## 3. Screening pipeline (Phase 2)

Three stages, so the expensive AI only sees jobs that are worth it:

**Stage 1: rule filter** (code, free)
- Dedupe by canonical URL, site job id, and a hash of title + company + text. Reposts are detected too.
- Hard filters from preferences: location/remote, blocklisted companies, must-avoid words (e.g. "10+ years", "security clearance"), job older than N days, and seniority words ("Principal", "Director") when they don't match.
- Each removed job is stored **with the reason**, so you can see what was filtered and fix the rules.

**Stage 2: fast screen** (Groq or Nemotron; JSON schema; ~2–5 s per job)
- Pulls the requirements (required vs preferred, years, must-have stack) and marks each as met / partial / unmet **against the evidence map**.
- `fit` is computed by `scoring.job_fit` (the existing real formula). The AI does not give the number.
- Jobs at fit ≥ 60 go to Stage 3.

**Stage 3: deep fit** (Claude, or your chosen engine)
- Runs the same analysis as the tailor step (red flags, keywords, current match %). It is cached, so tailoring later skips this work.
- Jobs at fit ≥ 70 (configurable) go to the **Inbox**.

**Priority score** (how the Inbox is ordered, not just by fit):
```
priority = fit × freshness × competition × effort
freshness:   posted <24h 1.0 · <3d 0.85 · <7d 0.6 · older 0.4
competition: <25 applicants 1.0 · <100 0.85 · 100+ 0.65 · unknown 0.8
effort:      easy apply / short form 1.0 · external ATS 0.9
```
Applying early matters a lot. On LinkedIn, the first ~24–48h gets most of the recruiter attention.

**Robustness**
- A worker thread pool (2 at a time by default), per-engine rate limiting, retry with backoff on 429/5xx, and a **fallback chain**: Groq → Nemotron → Claude.
- Schema validation on every AI answer. Invalid JSON gets one repair retry; after that the job is marked `error`, the pipeline keeps going, and the job can be retried from the UI.
- Every screen records engine, model and profile version, so results can be traced and re-run after the profile changes.

**Calibration** (so "70%" really means something)
- Hand-label 30 real jobs (apply / maybe / no) → save them as `tests/fixtures/jobs/`.
- A script measures agreement between the pipeline and your labels, and tunes the thresholds and filters.
- Run it again whenever the prompts change, so no change silently makes screening worse.

---

## 4. Chrome extension (Phase 3)

Manifest V3, loaded unpacked from `extension/` in the repo.

**Site adapters**: one small module per site with selectors, plus a generic fallback:
- LinkedIn (search results + job view), Indeed, Glassdoor, Rozee.pk, Wellfound, Bayt, Greenhouse/Lever/Ashby/Workday job pages.
- Fallback: JSON-LD `JobPosting`, which most sites include, then the largest text block on the page.
- Each adapter reports **selector health**. If a site changes its layout, the popup says "LinkedIn adapter broken: using fallback" instead of failing silently.

**Two modes**
1. **Scan this page**: reads every job card in the list (scrolls the list, follows "next page" up to a cap) and sends the URLs.
2. **Passive**: any job you open is sent automatically (can be turned off).

**Getting the description**
- LinkedIn: the server uses the guest endpoint, so no tabs are opened.
- Other sites: a background tab opens one job at a time, every 4–8 s with jitter, with a maximum per scan (e.g. 50). The page text is read and the tab closes.
- No clicking of Apply or other buttons, and no form filling.

**Popup**: server status, number of jobs queued / screened / shortlisted, "Open Inbox", and a pause button.

**Security** (important: a local server that accepts posts from a browser can be abused by any website you visit):
- The server only accepts `/api/scout/*` with a shared secret (`X-CVT-Token`, created on first run and shown once in CV Tailor for pasting into the extension).
- CORS is allowed only for the extension's `chrome-extension://<id>` origin.
- The server keeps binding to 127.0.0.1 only.

---

## 5. Inbox and apply flow (Phase 4)

A new **Inbox** section in the left sidebar:
- Each card shows: title, company, location, posted age, applicants, **fit %**, red-flag count, priority, and an **Open posting ↗** link.
- Filters: fit ≥, remote, posted within, source. Card actions: Tailor, Skip (with a reason, which trains the filters), Hide company.
- **Tailor CV**: loads the job and runs the existing tailor flow, reusing the cached Stage 3 analysis.
- The result page adds: **Open posting ↗**, **Mark applied**, **Copy recruiter message** (a 300-character LinkedIn note), and a cover letter where needed.
- **Mark applied** records the date and CV version and schedules a follow-up reminder (+7 days).

**Batch mode**: select the top N in the Inbox → tailor all of them in the background → review each one → apply. This gives volume without lowering quality.

---

## 6. Outcome tracking: find the leak (Phase 5)

Without this we are guessing why there are no offers.

- Applications statuses get more steps: `applied → viewed → reply → interview → offer / rejected / ghosted (auto after 21 days)`.
- A **Funnel dashboard** shows applied → reply rate → interview rate, split by role type, seniority, fit band, source, how early you applied, and CV version.
- **Gap report**: the most common missing requirements across all shortlisted jobs. It answers "what do I need to learn or build next", for example "Kubernetes missing in 41% of good-fit jobs → build a small project and add it to GitHub". This is the honest way to raise fit.

What the dashboard tells us:
- Low reply rate at high fit → CV/ATS problem → improve the CV.
- Low reply rate at low fit → targeting problem → raise the threshold.
- Replies but no interviews → screening calls → interview prep in the kit.
- Very few applications → volume problem → more sources, batch mode.

---

## 7. Testing and quality

- **Unit tests** (`pytest`): dedupe, hard filters, priority, `job_fit`, keyword matching, state transitions.
- **Adapter tests**: saved HTML snapshots per site in `tests/fixtures/pages/`; each adapter must pull title, company and text.
- **Contract tests**: every AI response shape is validated against its schema; a fake engine is used in CI.
- **Calibration eval** (section 3) before any prompt change.
- **End-to-end smoke test**: extension → server → screen → inbox → tailor, on 3 real jobs.
- **Logs**: `logs/scout.log` with job id, stage, engine, time taken and errors. A "Last scan report" is shown in the UI.

---

## 8. Phases and order

| # | Phase | Delivers | Done when |
|---|---|---|---|
| 1 | Profile knowledge | Profile page, GitHub + portfolio import, evidence map | evidence map is correct for your real GitHub/portfolio |
| 2 | Screening pipeline + SQLite | queue, 3 stages, fallback, priority, calibration script | ≥80% agreement with your 30 labels |
| 3 | Chrome extension | adapters, scan + passive modes, token auth | scans one LinkedIn and one Indeed page without errors |
| 4 | Inbox + apply flow | sidebar inbox, batch tailor, posting link, recruiter note | top job → tailored CV → posting opened in under 1 minute |
| 5 | Outcome tracking | funnel dashboard, gap report, follow-ups | dashboard shows your real data |

Phases 1 and 2 can be used on their own: paste job links into a bulk box before the extension exists.

---

## 9. Decisions needed from you

1. Sites to support first. Suggested: LinkedIn, Indeed, Rozee.pk, plus company ATS pages.
2. Your preferences: titles, locations, remote/onsite, visa, minimum salary, real years of experience.
3. Default screening engine. Suggested: Groq (fast, free tier); Nemotron as fallback; Claude for deep fit and tailoring.
4. Inbox threshold. Suggested: 70, adjusted after calibration.
5. 30 jobs to hand-label for calibration. About 15 minutes.

## 10. Risks

- **LinkedIn account risk**: kept low by throttling, caps, reading only, and no auto-actions. It is still against LinkedIn's terms to automate reading, so scans stay small.
- **Site layout changes**: handled by the JSON-LD fallback and selector-health warnings.
- **AI cost and limits**: handled by the three stages, caching, and the fallback chain.
- **RAM (16 GB)**: one background tab at a time and 2 AI workers. Claude CLI only runs in Stage 3.
