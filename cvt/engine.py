"""Prompts, JSON schemas and the two AI engines (Claude Code CLI, NVIDIA Nemotron)."""
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 900

# --------------------------------------------------------------------------- schemas

ANALYSIS_PROPS = {
    "job_title": {"type": "string"},
    "company": {"type": "string", "description": "Company name, or empty string if the JD does not name it"},
    "candidate_years": {"type": "string", "description": "Professional experience computed from CV dates, with the short calculation"},
    "fit_summary": {"type": "string", "description": "2-3 plain sentences on how well the candidate fits"},
    "strengths": {"type": "array", "items": {"type": "string"}, "description": "3-5 strongest, specific reasons they fit"},
    "requirements": {
        "type": "array",
        "description": "Every distinct requirement in the JD (8-20), judged against the candidate's real background",
        "items": {
            "type": "object", "required": ["requirement", "kind", "status", "evidence"],
            "properties": {
                "requirement": {"type": "string"},
                "kind": {"type": "string", "enum": ["required", "preferred"]},
                "status": {"type": "string", "enum": ["met", "partial", "unmet"]},
                "evidence": {"type": "string", "description": "What in the CV supports this, or what is missing"},
            },
        },
    },
    "red_flags": {
        "type": "array",
        "items": {
            "type": "object", "required": ["severity", "area", "requirement", "candidate", "advice"],
            "properties": {
                "severity": {"type": "string", "enum": ["critical", "warning"]},
                "area": {"type": "string", "enum": ["experience", "education", "certification", "location", "work_authorization",
                                                     "language", "seniority", "skills", "other"]},
                "requirement": {"type": "string"},
                "candidate": {"type": "string"},
                "advice": {"type": "string"},
            },
        },
    },
    "keywords": {
        "type": "array",
        "items": {
            "type": "object", "required": ["term", "variants", "category", "importance", "note"],
            "properties": {
                "term": {"type": "string", "description": "Exact wording from the JD"},
                "variants": {"type": "array", "items": {"type": "string"},
                             "description": "Other spellings an ATS would accept: acronym, full form, plural, e.g. ['PostgreSQL','Postgres']"},
                "category": {"type": "string", "enum": ["hard_skill", "tool", "domain", "qualification", "responsibility", "soft_skill"]},
                "importance": {"type": "string", "enum": ["high", "medium", "low"]},
                "note": {"type": "string", "description": "Where you used it in the CV, or why it can't be added truthfully"},
            },
        },
    },
    "changes": {
        "type": "array",
        "items": {"type": "object", "required": ["section", "what", "why"],
                  "properties": {"section": {"type": "string"}, "what": {"type": "string"}, "why": {"type": "string"}}},
    },
    "suggestions": {"type": "array", "items": {"type": "string"},
                    "description": "Things the candidate could add ONLY if true (missing keywords, metrics to dig up), each with a sample line"},
}
ANALYSIS_REQUIRED = list(ANALYSIS_PROPS)

CV_TEMPLATE_PROP = {
    "type": "object", "required": ["name", "headline", "contact", "sections"],
    "properties": {
        "name": {"type": "string"}, "headline": {"type": "string"},
        "contact": {"type": "array", "items": {"type": "string"}},
        "sections": {"type": "array", "items": {
            "type": "object", "required": ["title", "style"],
            "properties": {
                "title": {"type": "string"},
                "style": {"type": "string", "enum": ["paragraph", "entries", "inline"]},
                "paragraphs": {"type": "array", "items": {"type": "string"}},
                "entries": {"type": "array", "items": {"type": "object", "properties": {
                    "heading": {"type": "string"}, "subheading": {"type": "string"}, "date": {"type": "string"},
                    "text": {"type": "string"}, "bullets": {"type": "array", "items": {"type": "string"}}}}},
            }}},
    },
}

EDITS_PROP = {
    "type": "array",
    "items": {
        "type": "object", "required": ["action", "id"],
        "properties": {
            "action": {"type": "string", "enum": ["replace", "delete", "insert_after"]},
            "id": {"type": "integer"},
            "text": {"type": "string"},
            "like": {"type": "integer", "description": "For insert_after: id of a paragraph whose formatting to copy (e.g. a sibling bullet)"},
        },
    },
}


def schema(mode: str) -> dict:
    props = dict(ANALYSIS_PROPS)
    if mode == "docx":
        props["edits"] = EDITS_PROP
        req = ANALYSIS_REQUIRED + ["edits"]
    else:
        props["cv"] = CV_TEMPLATE_PROP
        req = ANALYSIS_REQUIRED + ["cv"]
    return {"type": "object", "required": req, "properties": props}


KIT_SCHEMA = {
    "type": "object",
    "required": ["cover_letter", "email_subject", "recruiter_note", "inmail", "why_role", "interview_questions", "red_flag_answers"],
    "properties": {
        "cover_letter": {"type": "string", "description": "Full cover letter, paragraphs separated by blank lines, 250-350 words"},
        "email_subject": {"type": "string"},
        "recruiter_note": {"type": "string", "description": "LinkedIn connection note, max 300 characters"},
        "inmail": {"type": "string", "description": "Short message to the recruiter/hiring manager, 80-130 words"},
        "why_role": {"type": "string", "description": "Answer to 'Why do you want this role?', 3-4 sentences"},
        "interview_questions": {"type": "array", "items": {"type": "object", "required": ["question", "talking_points"],
                                "properties": {"question": {"type": "string"}, "talking_points": {"type": "string"}}}},
        "red_flag_answers": {"type": "array", "items": {"type": "object", "required": ["concern", "answer"],
                             "properties": {"concern": {"type": "string"}, "answer": {"type": "string"}}}},
    },
}

# --------------------------------------------------------------------------- prompts

SYSTEM = """You are a senior technical recruiter and professional CV writer who gets candidates interviews.
You tailor a candidate's CV to one job and output ONLY the JSON requested.

GROUND RULE - TRUTH: never invent employers, titles, dates, degrees, certifications, numbers/metrics, tools or
responsibilities the original CV gives no evidence of. Rephrase, reframe, reorder, condense, and surface what is
already true. If a JD item has no evidence, leave it out of the CV and put it in suggestions instead.

PART A - Job fit (honest; it protects the candidate's time):
- Work out the candidate's professional experience from CV dates up to TODAY (given). Count overlapping roles once.
  Education does not count; research/internships count only as "related" - say so.
- requirements: list every distinct requirement in the JD (8-20). kind = required or preferred. status = met /
  partial / unmet based on the ORIGINAL CV and the candidate's real background. evidence = what supports it or what is missing.
- red_flags: "critical" when a REQUIRED item is clearly not met (e.g. JD: 3+ years, CV: about 1.5 years); "warning"
  when preferred, partly met, or unclear (location, visa, on-site, language, seniority, clearance, degree field).
  Quote the requirement, say what the CV shows, give practical advice (cover letter / interview / still worth applying?).
- strengths: 3-5 specific reasons they fit.

PART B - Keywords: 15-35 keywords using the JD's exact wording, with variants an ATS would accept (acronym + full
form, common spellings). importance: high = required, repeated or in the title; medium = preferred; low = nice to have.

PART C - Rewrite the CV to maximise interview chances (go well beyond inserting keywords):
- Headline/title line: mirror the target job title where the background honestly supports it.
- Summary: rewrite into 2-4 sharp lines: who they are for THIS role, years/level, 2-3 strongest relevant
  achievements or skills, using the JD's language. No clichés ("hard-working", "passionate", "team player").
- Every bullet: strong action verb + what was done + how (tools/methods the JD cares about) + result/impact.
  Keep every original number. If impact is stated or clearly implied elsewhere in the CV, make it explicit; never make up figures.
- Replace weak phrasing ("responsible for", "worked on", "helped with", "involved in"), passive voice, filler,
  first-person words. Past tense for past roles, present tense for the current role. Consistent date format.
- Relevance first: inside each role put the bullets most relevant to this job first; condense or cut bullets that
  don't help for this job (never drop a whole job, degree or date). Bring forward projects that prove JD skills.
- Skills: put JD-matching skills first in each group, write acronym + full form once for key terms
  (e.g. "Retrieval-Augmented Generation (RAG)"), drop items that are irrelevant or dated for this role.
- Use standard section headings an ATS understands (Summary, Experience, Projects, Skills, Education, Certifications).
- Weave keywords naturally; each keyword at most 2-3 times overall; no keyword lists hidden in sentences.
- Professional, specific, confident, plain English. Keep the candidate's spelling variant (US/UK). No markdown, no emojis.
- Keep name and contact details exactly as given.

changes: list the meaningful edits with a short reason each.

VOICE OF THE REPORT: every analysis field (fit_summary, candidate_years, strengths, evidence, red flags, advice, notes,
changes, suggestions) speaks directly to the candidate as "you"/"your" - never "he", "she", "they" or "the candidate".
"""

DOCX_RULES = """
MODE: EDIT THE CANDIDATE'S WORD DOCUMENT IN PLACE. Their layout and design must stay EXACTLY the same.
You get the document as numbered paragraphs: {id, kind, text, segments?, locked?}.
- Return "edits": only paragraphs you change. action "replace" (new text for paragraph id), "delete" (remove a weak
  bullet), or "insert_after" (add a new bullet after paragraph id, copying the formatting of paragraph "like",
  normally a sibling bullet). Use insert_after rarely (at most 3) and only for content backed by the original CV.
- If a paragraph has "segments": N, its text has N parts separated by the character ‖ - each part has its own
  formatting (e.g. bold label ‖ normal text, or job title ‖ tab ‖ date). Your new text MUST keep exactly N parts in
  the same order and roles (bold label stays a label, a lone tab stays "\\t", dates stay dates). A bullet symbol
  part like "•" must be kept unchanged.
- Keep tab characters (\\t) and line breaks (\\n) where the original has them; they control alignment.
- Never edit paragraphs with "locked": true (contact links, fields).
- DEPTH: this is a real rewrite, not a keyword pass. Rewrite the headline and summary, and rewrite most experience
  and project bullets so each one is sharper, results-led and aimed at THIS job. Reordering alone is not enough. Only
  leave a paragraph unchanged when it is already ideal for this job.
- LENGTH: the tailored CV must fit the same number of pages. Keep each paragraph within about ±25% of its original
  length and the total length within ±5%. If you add words in one place, cut them elsewhere (e.g. trim an irrelevant bullet).
- Do not reorder sections. To reorder bullets within a role, replace the texts of those bullet paragraphs in the new order.
- You may rename a non-standard section heading to a standard one, keeping its casing style (e.g. ALL CAPS).
"""

TEMPLATE_RULES = """
MODE: CLEAN ATS TEMPLATE. Return the whole tailored CV in "cv": name, headline, contact[], sections[].
style "paragraph" = summary text in paragraphs; "entries" = jobs/projects/education (heading = role or degree,
subheading = company/school, date, optional text, bullets); "inline" = skills as entries with heading = group label
and text = comma-separated items. Target length: {pages}.
"""


def today() -> str:
    return time.strftime("%d %B %Y")


def build_tailor_prompt(mode, original_text, jd_text, opts, paragraphs=None, base_text=None, instruction=None,
                        prev_analysis=None) -> tuple:
    system = SYSTEM + (DOCX_RULES if mode == "docx" else TEMPLATE_RULES.format(pages=opts.get("pages") or "2 pages"))
    parts = [f"TODAY: {today()}"]
    if opts.get("notes"):
        parts.append("Extra instructions from the candidate: " + opts["notes"].strip())
    if instruction:
        parts.append("The candidate reviewed the current version and asks for this change (apply it, keep all other "
                     "improvements, all rules still apply, re-check facts against the ORIGINAL CV):\n<change_request>\n"
                     + instruction + "\n</change_request>")
    parts.append("<job_description>\n" + jd_text + "\n</job_description>")
    parts.append("<original_cv>  (source of truth for facts)\n" + original_text + "\n</original_cv>")
    if mode == "docx":
        label = "current version of the document (edit this)" if instruction or base_text else "the document to edit"
        parts.append(f"<document_paragraphs>  ({label})\n" + json.dumps(paragraphs, ensure_ascii=False, indent=0)
                     + "\n</document_paragraphs>")
    elif base_text:
        parts.append("<current_cv>  (latest tailored version - start from it)\n" + base_text + "\n</current_cv>")
    if prev_analysis:
        parts.append("<previous_analysis>\n" + json.dumps(prev_analysis, ensure_ascii=False) + "\n</previous_analysis>")
    parts.append("Return the JSON now.")
    return system, "\n\n".join(parts)


KIT_SYSTEM = """You are a career coach writing application materials for a real candidate. Use ONLY facts from the
CV provided; never invent experience, numbers or employers. Plain, confident, specific English; no clichés, no
markdown, no emojis. Address red flags honestly and positively (transferable experience, fast learning with proof),
never by lying. Output only the JSON requested."""


def build_kit_prompt(cv_text, jd_text, analysis) -> tuple:
    brief = {k: analysis.get(k) for k in ("job_title", "company", "candidate_years", "strengths", "red_flags", "requirements")}
    user = "\n\n".join([
        f"TODAY: {today()}",
        "Write: a tailored cover letter (250-350 words, addressed to the Hiring Manager unless a name is in the JD, "
        "sign off with the candidate's name), an email subject line for sending the application, a LinkedIn connection "
        "note (max 300 characters), a short InMail to the recruiter (80-130 words), an answer to 'Why do you want this "
        "role?', 6-8 likely interview questions with talking points drawn from the CV (STAR-style where useful), and an "
        "honest answer for each red flag.",
        "<job_description>\n" + jd_text + "\n</job_description>",
        "<candidate_cv>\n" + cv_text + "\n</candidate_cv>",
        "<fit_analysis>\n" + json.dumps(brief, ensure_ascii=False) + "\n</fit_analysis>",
    ])
    return KIT_SYSTEM, user

# --------------------------------------------------------------------------- engines


def claude_exe():
    return shutil.which("claude") or shutil.which("claude.exe") or shutil.which("claude.cmd")


def parse_json_text(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("The AI did not return JSON")
    return json.loads(text[start:end + 1])


def run_claude(system, prompt, sch, model, workdir: Path, tag="claude") -> dict:
    exe = claude_exe()
    if not exe:
        raise RuntimeError("The `claude` CLI was not found. Install Claude Code and log in, or pick Nemotron.")
    cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(sch), "--system-prompt", system,
           "--tools", "", "--no-session-persistence"]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=str(workdir), timeout=TIMEOUT)
    (workdir / f"{tag}_raw.txt").write_text(proc.stdout + "\n\n--- stderr ---\n" + proc.stderr, encoding="utf-8")
    if proc.returncode != 0 and not proc.stdout.strip():
        raise RuntimeError(f"claude exited with code {proc.returncode}: {proc.stderr.strip()[:800]}")
    env = parse_json_text(proc.stdout)
    if env.get("is_error"):
        raise RuntimeError(f"Claude Code error: {env.get('result') or env}")
    if isinstance(env.get("structured_output"), dict):
        return env["structured_output"]
    res = env.get("result", "")
    return res if isinstance(res, dict) else parse_json_text(res)


# Providers with an OpenAI-compatible chat API (+ Anthropic's own API). Keys and models come from .env.
PROVIDERS = {
    "nemotron":   {"label": "NVIDIA Nemotron 3 Ultra", "key": "NVIDIA_API_KEY", "base_env": "NVIDIA_BASE_URL",
                   "base": "https://integrate.api.nvidia.com/v1", "model_env": "NVIDIA_MODEL",
                   "model": "nvidia/nemotron-3-ultra-550b-a55b", "max_tokens": 20000},
    "openai":     {"label": "OpenAI", "key": "OPENAI_API_KEY", "base_env": "OPENAI_BASE_URL", "base": "https://api.openai.com/v1",
                   "model_env": "OPENAI_MODEL", "model": "gpt-4.1", "max_tokens": 16000},
    "gemini":     {"label": "Google Gemini", "key": "GEMINI_API_KEY", "base_env": "GEMINI_BASE_URL",
                   "base": "https://generativelanguage.googleapis.com/v1beta/openai", "model_env": "GEMINI_MODEL",
                   "model": "gemini-2.5-flash", "max_tokens": 16000},
    "groq":       {"label": "Groq", "key": "GROQ_API_KEY", "base_env": "GROQ_BASE_URL", "base": "https://api.groq.com/openai/v1",
                   "model_env": "GROQ_MODEL", "model": "llama-3.3-70b-versatile", "max_tokens": 16000},
    "anthropic":  {"label": "Anthropic API (Claude)", "key": "ANTHROPIC_API_KEY", "base_env": "ANTHROPIC_BASE_URL",
                   "base": "https://api.anthropic.com/v1", "model_env": "ANTHROPIC_MODEL", "model": "claude-sonnet-5-5",
                   "max_tokens": 16000, "native": "anthropic"},
    "openrouter": {"label": "OpenRouter", "key": "OPENROUTER_API_KEY", "base_env": "OPENROUTER_BASE_URL",
                   "base": "https://openrouter.ai/api/v1", "model_env": "OPENROUTER_MODEL", "model": "openrouter/auto", "max_tokens": 16000},
    "mistral":    {"label": "Mistral", "key": "MISTRAL_API_KEY", "base_env": "MISTRAL_BASE_URL", "base": "https://api.mistral.ai/v1",
                   "model_env": "MISTRAL_MODEL", "model": "mistral-large-latest", "max_tokens": 16000},
    "deepseek":   {"label": "DeepSeek", "key": "DEEPSEEK_API_KEY", "base_env": "DEEPSEEK_BASE_URL", "base": "https://api.deepseek.com/v1",
                   "model_env": "DEEPSEEK_MODEL", "model": "deepseek-chat", "max_tokens": 8000},
    "together":   {"label": "Together AI", "key": "TOGETHER_API_KEY", "base_env": "TOGETHER_BASE_URL", "base": "https://api.together.xyz/v1",
                   "model_env": "TOGETHER_MODEL", "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo", "max_tokens": 16000},
    "xai":        {"label": "xAI Grok", "key": "XAI_API_KEY", "base_env": "XAI_BASE_URL", "base": "https://api.x.ai/v1",
                   "model_env": "XAI_MODEL", "model": "grok-4", "max_tokens": 16000},
}


def provider_model(pid: str) -> str:
    p = PROVIDERS[pid]
    return os.environ.get(p["model_env"]) or p["model"]


def providers_status() -> list:
    return [{"id": pid, "label": p["label"], "model": provider_model(pid), "available": bool(os.environ.get(p["key"])),
             "key": p["key"]} for pid, p in PROVIDERS.items()]


def _post(url, body, headers):
    req = urllib.request.Request(url, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8")


def run_provider(pid, system, prompt, sch, workdir: Path, tag="api") -> dict:
    p = PROVIDERS[pid]
    key = os.environ.get(p["key"])
    if not key:
        raise RuntimeError(f"{p['key']} is not set. Add it to the .env file next to app.py.")
    base = (os.environ.get(p["base_env"]) or p["base"]).rstrip("/")
    model = provider_model(pid)
    sys_full = system + "\nReturn ONE JSON object matching this JSON Schema (all required fields), and nothing else:\n" + json.dumps(sch)
    try:
        if p.get("native") == "anthropic":
            raw = _post(base + "/messages", {"model": model, "max_tokens": p["max_tokens"], "system": sys_full,
                                             "messages": [{"role": "user", "content": prompt}]},
                        {"x-api-key": key, "anthropic-version": "2023-06-01"})
            (workdir / f"{tag}_raw.txt").write_text(raw, encoding="utf-8")
            content = "".join(b.get("text", "") for b in json.loads(raw).get("content", []) if b.get("type") == "text")
            return parse_json_text(content)
        body = {"model": model, "temperature": 0.4, "max_tokens": p["max_tokens"],
                "messages": [{"role": "system", "content": sys_full}, {"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"}}
        headers = {"Authorization": "Bearer " + key}
        try:
            raw = _post(base + "/chat/completions", body, headers)
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")
            if e.code == 400 and ("response_format" in msg or "json" in msg.lower()):
                body.pop("response_format")          # provider/model without JSON mode: rely on the prompt
                raw = _post(base + "/chat/completions", body, headers)
            else:
                raise RuntimeError(f"{p['label']} API error {e.code}: {msg[:500]}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{p['label']} API error {e.code}: {e.read().decode('utf-8', 'replace')[:500]}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Could not reach {p['label']}: {e.reason}")
    (workdir / f"{tag}_raw.txt").write_text(raw, encoding="utf-8")
    return parse_json_text(json.loads(raw)["choices"][0]["message"].get("content") or "")


def call(system, prompt, sch, model: str, workdir: Path, tag="tailor") -> dict:
    """model: '', 'opus', 'sonnet', 'haiku' (Claude Code CLI) or a provider id from PROVIDERS."""
    if model in PROVIDERS:
        return run_provider(model, system, prompt, sch, workdir, tag=f"{tag}_{model}")
    return run_claude(system, prompt, sch, model or None, workdir, tag=tag + "_claude")


def engine_label(model: str) -> str:
    if model in PROVIDERS:
        return f"{PROVIDERS[model]['label']} ({provider_model(model)})"
    return {"opus": "Claude Opus", "sonnet": "Claude Sonnet", "haiku": "Claude Haiku"}.get(model or "", "Claude")
