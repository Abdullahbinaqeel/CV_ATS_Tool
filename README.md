# CV Tailor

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
