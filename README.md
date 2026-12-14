# Sur Mesure

*Your CV, made to measure for every job. (Formerly "CV Tailor".)*

Upload your CV and a job (link or text). The AI rewrites your CV for that job **in your own format**, tells you honestly how well you fit, and writes your application kit.

## Run
Double-click `start.bat` (it also closes any old copy that's still running). The browser opens http://localhost:8765.

Needs: Python 3.10+, `pip install -r requirements.txt`, LibreOffice or Microsoft Word (for PDFs in your format), and either the `claude` CLI logged in or at least one API key in `.env` (copy `.env.example`).

## What it does
- **Keeps your formatting**: upload your CV as **Word (.docx)** and only the words change. Fonts, colours, bullets, spacing and layout stay the same. If you upload a PDF, the app asks for the Word file, or converts the PDF (close, but check it), or uses a clean ATS template.
- **Real rewrite, not just keywords**: sharper headline and summary, results-led bullets, the most relevant work first, standard ATS headings, the job's language. It never invents jobs, dates, numbers or skills.
- **Honest scores, calculated by code**:
  - *CV match before → after*: share of the job's keywords really found in your CV text (weighted by importance).
  - *Job fit*: share of the job's requirements your background meets. Rewording can't change this.
  - *ATS check*: rule-based checks (contact details, headings, text boxes, tables, length, date formats, page count).
- **Red alerts and warnings**: e.g. "needs 3+ years, you have about 1.5", with advice on what to do.
- **Job links**: LinkedIn (no login needed), Greenhouse, Lever, most company career pages. Indeed and other sites that block bots: paste the text.
- **Application kit**: cover letter (Word), email subject, LinkedIn note, recruiter InMail, "Why this role?" answer, likely interview questions with talking points, and answers for your red flags.
- **Quick changes**: one-click "fit on one page", "more results-focused" and similar, or type your own request. Each change is a new version.
- **My applications**: every job gets its own folder in `applications/` (e.g. `2026-12-05 Dev Ops Engineer - Elite IT Team/`) with the tailored CV (Word, PDF, text), cover letter, job description, application kit and `application.json` (scores + status). The tracker reads these folders, so set statuses in the app or edit the JSON.
- **Light/dark theme** and a **collapsible input panel** (buttons in the top bar).
- **Saved CV**: your last CV is remembered. You can start the next job from your last tailored version.
- **Models**: Claude (default, Opus, Sonnet, Haiku) through Claude Code, or any provider you have a key for: NVIDIA Nemotron, OpenAI, Google Gemini, Groq, Anthropic API, OpenRouter, Mistral, DeepSeek, Together AI, xAI Grok. Put keys in `.env` (see `.env.example`); `*_MODEL` lines pick a different model.

Private files (git-ignored): `.env` (API key), `cache/` (saved CV), `runs/` (working files, all versions), `applications/` (your applications).

## Install (for anyone)

1. Install **Python 3.11+**, then in this folder run `pip install -r requirements.txt`.
2. Give it an AI: install **Claude Code** and log in (`claude` once), and/or copy `.env.example` to `.env` and add
   any API key (Groq, Gemini, OpenAI, NVIDIA, ...). Groq's free tier is good for job screening.
3. Optional, for exact-format PDFs: install **LibreOffice**.
4. Double-click `start.bat` (or `python app.py`). The browser opens at http://localhost:8765.
5. A **setup wizard** runs on first start: choose *just tailor my CV* or *also find jobs for me*, then add your CV,
   your profile links (GitHub, portfolio, LinkedIn text, extra facts), the jobs you want, your AI engines and the
   Chrome extension. Reopen it any time with the gear button.

Each person runs their own copy: CV, profile, settings, jobs and applications stay in local git-ignored folders.

## Everything stays in sync

- Filters and engines are one settings file used by both the app and the extension. A change in either shows up in
  the other within seconds.
- Changing a filter or the fit threshold re-checks all scanned jobs at once, without any AI calls. Jobs that now pass
  the filters but were never screened go to the AI queue.
- Rebuilding your profile re-screens your recent open jobs. If your CV changes, the app asks you to rebuild the
  profile first; with no profile, the jobs are re-screened straight away.
- Tailoring a job from the inbox marks it as tailored and links it to its application folder. Status changes there
  show in the inbox.

## Job Scout (Chrome extension + job inbox)

Finds jobs that fit you, so you only tailor and apply where you have a real chance.

1. **Build your profile**: open **Job search** and enter your GitHub username, portfolio URL, LinkedIn text and any
   extra true facts, then press *Build / refresh my profile*. The AI makes a skill evidence map where every skill
   links to its proof. Screening uses it, and tailoring may add proven skills/projects your CV doesn't show yet.
2. **Set your filters** on the same page (or in the extension popup; both use one settings file).
3. **Install the extension**: open `chrome://extensions`, turn on *Developer mode*, click *Load unpacked*, and pick
   the `extension` folder. Pin it.
4. **Scan**: open a job search on LinkedIn, Indeed or Rozee.pk and press *Scan this page*. The extension reads the
   job cards. CV Tailor fetches LinkedIn jobs itself; for other sites the extension opens the pages one at a time in
   background tabs (slowly, capped per scan). With *passive mode* on, any job you open is sent too.
5. **Inbox**: in CV Tailor, switch the left panel to **Job inbox**. Jobs with fit ≥ your threshold are listed,
   best first. Pick one, press *Tailor CV*, then *Open job posting ↗* and apply.

How a job is screened:

| Stage | What | Cost |
|---|---|---|
| 1. Rules | duplicate check, title keywords, excluded seniority words, years asked vs yours, age, location / work mode, blocklist | free |
| 2. Screen | fast AI (Groq by default) judges each requirement against your profile; fit is computed by code | ~5 s |
| 3. Deep check | jobs with fit ≥ 60% are checked again with Claude and your full CV | ~30-60 s |

Every filtered job keeps its reason (see *All scanned jobs*); press *Screen anyway* to override. If an engine has no
key, hits a rate limit or fails, the next one is used. The extension only reads pages: it never clicks Apply or
fills forms. It talks only to CV Tailor on your PC, using a token that CV Tailor creates on first run.

Data lives in `data/` (scout.db, settings.json, token) and `profile/`, both git-ignored.
Tests: `python -m unittest discover -s tests -v`
