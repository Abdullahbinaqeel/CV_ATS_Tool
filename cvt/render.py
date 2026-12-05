"""Clean ATS template rendering (used when no Word file is given) + PDF helpers."""
import html
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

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


def cv_to_text(data: dict) -> str:
    cv = data.get("cv", {})
    lines = [cv.get("name", ""), cv.get("headline", ""), " | ".join(cv.get("contact") or []), ""]
    for sec in cv.get("sections", []):
        lines.append(sec.get("title", "").upper())
        lines += sec.get("paragraphs") or []
        for e in sec.get("entries") or []:
            if sec.get("style") == "inline":
                head, body = split_label(e)
                lines.append(f"{head}: {body}" if head else body)
                continue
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


def soffice() -> str | None:
    for p in (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if os.path.exists(p):
            return p
    return shutil.which("soffice") or shutil.which("libreoffice")


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> bool:
    """Convert with Microsoft Word if available (exact), else LibreOffice. Returns True on success."""
    docx_path, pdf_path = Path(docx_path).resolve(), Path(pdf_path).resolve()
    try:  # Microsoft Word via COM (only if pywin32 + Word are installed)
        import win32com.client  # type: ignore
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        try:
            d = word.Documents.Open(str(docx_path), ReadOnly=True)
            d.SaveAs(str(pdf_path), FileFormat=17)
            d.Close(False)
        finally:
            word.Quit()
        if pdf_path.exists():
            return True
    except Exception:
        pass
    exe = soffice()
    if not exe:
        return False
    with tempfile.TemporaryDirectory() as prof, tempfile.TemporaryDirectory() as out:
        subprocess.run([exe, f"-env:UserInstallation={Path(prof).as_uri()}", "--headless", "--convert-to", "pdf",
                        "--outdir", out, str(docx_path)], capture_output=True, timeout=180)
        produced = Path(out) / (docx_path.stem + ".pdf")
        if produced.exists():
            shutil.move(str(produced), str(pdf_path))
            return True
    return False


def pdf_pages(pdf_path: Path):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    try:
        with fitz.open(str(pdf_path)) as d:
            return len(d)
    except Exception:
        return None


def cover_letter_docx(text: str, name: str, contact: str, path: Path):
    import docx
    from docx.shared import Mm, Pt
    d = docx.Document()
    s = d.sections[0]
    s.page_height, s.page_width = Mm(297), Mm(210)
    s.left_margin = s.right_margin = Mm(22)
    s.top_margin = s.bottom_margin = Mm(20)
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(11)
    st.paragraph_format.space_after = Pt(8)
    st.paragraph_format.line_spacing = 1.15
    if name:
        r = d.add_paragraph().add_run(name)
        r.bold, r.font.size = True, Pt(16)
    if contact:
        p = d.add_paragraph(contact)
        p.runs[0].font.size = Pt(9.5)
    import time as _t
    d.add_paragraph(_t.strftime("%d %B %Y"))
    for para in [x.strip() for x in re.split(r"\n\s*\n", text) if x.strip()]:
        d.add_paragraph(para.replace("\n", " ") if not para.lower().startswith(("sincerely", "best", "kind regards", "regards")) else para)
    d.save(str(path))
