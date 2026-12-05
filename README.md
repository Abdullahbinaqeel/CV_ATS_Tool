# CV Tailor

Upload your CV and a job description. Claude Code pulls out the JD keywords and rewrites your CV around them, without making anything up.

## Run
Double-click `start.bat` (or run `python app.py`). The browser opens http://localhost:8765.

Needs: Python 3.10+, PyMuPDF, python-docx, Edge or Chrome (for the PDF), and the `claude` CLI logged in. No API key: it uses your Claude Code login (`claude -p`).

## How it works
1. Your CV (PDF/DOCX/TXT) is turned into text; the JD is pasted or uploaded.
2. `claude -p` is called with a strict JSON schema and these rules: use the JD's exact wording, only add a keyword when your CV already shows evidence for it, keep every job, date and number, no keyword stuffing.
3. You get: before/after match score, every keyword marked Added / Already in CV / Missing, a list of changes, suggestions for the missing keywords, and the new CV as PDF and DOCX.
4. "Want changes?" sends a follow-up request (e.g. "shorter summary") and creates the next version.

Every run is saved in `runs/<date-time>/`: original text, JD, JSON result, and each version's PDF/DOCX/HTML.

## Engines
Pick one in the UI:
- **Claude Code**: uses your local `claude` login (`claude -p`), with Opus/Sonnet/Haiku to choose from.
- **NVIDIA Nemotron 3 Ultra**: copy `.env.example` to `.env` and set `NVIDIA_API_KEY`. `.env` is git-ignored.

## Job links, job fit and saved CV
- **Job link**: paste a LinkedIn job link (or Greenhouse, Lever, company career pages and other sites) and press Fetch. The job text fills in so you can check it. Some sites (e.g. Indeed) block automatic access; paste the text for those.
- **Job fit**: a 0-100 fit score, a strong/good/partial/weak verdict, your experience worked out from your CV dates, reasons you fit, and red flags. A **red alert** means a required item isn't met (e.g. 3+ years asked, you have 1.5). A **warning** means it's preferred or unclear (e.g. location).
- **Saved CV**: your last uploaded CV and last tailored result are kept in `cache/` and come back when you reopen the app. Choose "Start from: my last tailored CV" to build on it. "Forget" removes the saved CV. `cache/` is git-ignored.
