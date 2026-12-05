"""Format-preserving editing of a Word CV.

The CV is read as a list of numbered paragraphs (body, tables and text boxes). Inside each
paragraph, runs with identical formatting are grouped into "segments" (e.g. a bold label and
normal text, or a bold job title and a tab + date). The model returns new text per paragraph
with the same segments separated by SEP, and we write each segment's text back into its own
runs, so fonts, sizes, colours, bullets, tabs, spacing and layout stay exactly as they were.
"""
import copy
import re
from pathlib import Path

import docx
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

SEP = "‖"
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
TEXT_TAGS = {qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr"), qn("w:noBreakHyphen")}


def _in_fallback(el) -> bool:
    a = el.getparent()
    while a is not None:
        if a.tag == MC_FALLBACK:
            return True
        a = a.getparent()
    return False


def _runs(p):
    """Yield (run, in_hyperlink) for runs whose nearest paragraph is p (skips runs inside nested text boxes)."""
    for r in p.iter(qn("w:r")):
        anc, link = r.getparent(), False
        while anc is not None and anc.tag != qn("w:p"):
            if anc.tag == qn("w:hyperlink"):
                link = True
            if anc.tag == MC_FALLBACK:
                break
            anc = anc.getparent()
        if anc is p:
            yield r, link


def _run_text(r) -> str:
    out = []
    for c in r:
        if c.tag == qn("w:t"):
            out.append(c.text or "")
        elif c.tag == qn("w:tab"):
            out.append("\t")
        elif c.tag in (qn("w:br"), qn("w:cr")):
            out.append("\n")
        elif c.tag == qn("w:noBreakHyphen"):
            out.append("-")
    return "".join(out)


def _fmt_key(r) -> str:
    rpr = r.find(qn("w:rPr"))
    if rpr is None:
        return ""
    rpr = copy.deepcopy(rpr)
    for el in rpr.iter():
        for a in list(el.attrib):
            if "rsid" in a:
                del el.attrib[a]
    from lxml import etree
    return etree.tostring(rpr).decode()


def _segments(p):
    """List of segments; each segment is a list of run elements with the same formatting."""
    segs, keys, locked = [], [], False
    for r, link in _runs(p):
        if r.find(qn("w:instrText")) is not None or r.find(qn("w:fldChar")) is not None:
            locked = True
        if link:
            locked = True
        if not _run_text(r):
            continue
        k = _fmt_key(r) + ("|link" if link else "")
        if segs and keys[-1] == k:
            segs[-1].append(r)
        else:
            segs.append([r])
            keys.append(k)
    if p.find(qn("w:fldSimple")) is not None:
        locked = True
    return segs, locked


def _write_run(r, text: str):
    for c in list(r):
        if c.tag in TEXT_TAGS:
            r.remove(c)
    for piece in re.split(r"(\t|\n)", text):
        if piece == "\t":
            r.append(OxmlElement("w:tab"))
        elif piece == "\n":
            r.append(OxmlElement("w:br"))
        elif piece:
            t = OxmlElement("w:t")
            t.text = piece
            t.set(qn("xml:space"), "preserve")
            r.append(t)


def _set_text(p, new_text: str) -> bool:
    segs, _ = _segments(p)
    if not segs:
        return False
    parts = new_text.split(SEP) if len(segs) > 1 else [new_text.replace(SEP, "")]
    if len(parts) != len(segs):
        # Segment count changed: keep the first segment's text style for a short label prefix if it
        # still matches, otherwise put everything into the longest segment.
        flat = new_text.replace(SEP, "")
        first = "".join(_run_text(r) for r in segs[0])
        if len(segs) >= 2 and first.strip() and flat.startswith(first):
            parts = [first, flat[len(first):]] + [""] * (len(segs) - 2)
        else:
            longest = max(range(len(segs)), key=lambda i: sum(len(_run_text(r)) for r in segs[i]))
            parts = ["" for _ in segs]
            parts[longest] = flat
    for seg, part in zip(segs, parts):
        _write_run(seg[0], part)
        for r in seg[1:]:
            _write_run(r, "")
    return True


def _kind(p) -> str:
    ppr = p.find(qn("w:pPr"))
    style = ""
    if ppr is not None:
        ps = ppr.find(qn("w:pStyle"))
        style = (ps.get(qn("w:val")) or "") if ps is not None else ""
        if ppr.find(qn("w:numPr")) is not None:
            return "bullet"
    s = style.lower()
    if "heading" in s or s == "title":
        return "heading"
    if "list" in s:
        return "bullet"
    return "text"


def _paragraph_elements(doc):
    for p in doc.element.body.iter(qn("w:p")):
        if not _in_fallback(p):
            yield p


def read_paragraphs(path: Path):
    """Return (doc, items). items: [{id, text, segments, locked, kind, el}] for non-empty paragraphs."""
    doc = docx.Document(str(path))
    items = []
    for p in _paragraph_elements(doc):
        segs, locked = _segments(p)
        texts = ["".join(_run_text(r) for r in s) for s in segs]
        text = SEP.join(texts) if len(texts) > 1 else "".join(texts)
        if not text.replace(SEP, "").strip():
            continue
        items.append({"id": len(items) + 1, "text": text, "segments": len(segs), "locked": locked,
                      "kind": _kind(p), "el": p})
    # Short all-caps / bold one-liners are usually section headings in custom templates
    for it in items:
        plain = it["text"].replace(SEP, "").strip()
        if it["kind"] == "text" and len(plain) <= 40 and plain.upper() == plain and any(c.isalpha() for c in plain):
            it["kind"] = "heading"
    return doc, items


def plain_text(items) -> str:
    return "\n".join(i["text"].replace(SEP, "") for i in items)


def doc_text(path: Path) -> str:
    return plain_text(read_paragraphs(path)[1])


def for_prompt(items) -> list:
    out = []
    for i in items:
        d = {"id": i["id"], "kind": i["kind"], "text": i["text"]}
        if i["segments"] > 1:
            d["segments"] = i["segments"]
        if i["locked"]:
            d["locked"] = True
        out.append(d)
    return out


def apply_edits(src: Path, dst: Path, edits: list) -> list:
    """Apply model edits to a copy of src, save to dst. Returns a diff list for the UI."""
    doc, items = read_paragraphs(src)
    by_id = {i["id"]: i for i in items}
    diff = []
    edits = [e for e in edits or [] if isinstance(e, dict) and e.get("id") in by_id and not by_id[e["id"]]["locked"]]

    # 1) inserts (clone formatting of `like` or the anchor), keeping their order per anchor
    last_inserted = {}
    for e in edits:
        if e.get("action") != "insert_after" or not (e.get("text") or "").strip():
            continue
        anchor = by_id[e["id"]]
        tmpl = by_id.get(e.get("like")) or anchor
        new_p = copy.deepcopy(tmpl["el"])
        # drop nested drawings / text boxes from the clone
        for r in list(new_p.iter(qn("w:r"))):
            if r.find(qn("w:drawing")) is not None or r.find(qn("w:pict")) is not None:
                r.getparent().remove(r)
        if not _set_text(new_p, e["text"]):
            continue
        after = last_inserted.get(e["id"], anchor["el"])
        after.addnext(new_p)
        last_inserted[e["id"]] = new_p
        diff.append({"id": e["id"], "action": "insert", "old": "", "new": e["text"].replace(SEP, "")})

    # 2) replacements
    for e in edits:
        if e.get("action") != "replace":
            continue
        it = by_id[e["id"]]
        new = e.get("text") or ""
        if new.replace(SEP, "").strip() == it["text"].replace(SEP, "").strip():
            continue
        if _set_text(it["el"], new):
            diff.append({"id": e["id"], "action": "replace", "old": it["text"].replace(SEP, ""), "new": new.replace(SEP, "")})

    # 3) deletions (never leave a table cell without a paragraph)
    for e in edits:
        if e.get("action") != "delete":
            continue
        it = by_id[e["id"]]
        p = it["el"]
        parent = p.getparent()
        if parent is None:
            continue
        if parent.tag == qn("w:tc") and len(parent.findall(qn("w:p"))) <= 1:
            _set_text(p, "")
        else:
            parent.remove(p)
        diff.append({"id": e["id"], "action": "delete", "old": it["text"].replace(SEP, ""), "new": ""})

    doc.save(str(dst))
    diff.sort(key=lambda d: (d["id"], {"replace": 0, "delete": 0, "insert": 1}[d["action"]]))
    return diff


def _clean_font(v: str) -> str:
    base = re.sub(r"^[A-Z]{6}\+", "", v or "")                    # subset prefix ABCDEF+
    base = re.split(r"[-,]", base)[0]                             # -Bold, ,Italic
    base = re.sub(r"(PSMT|MT|PS)$", "", base)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base).strip()      # TimesNewRoman -> Times New Roman


def _pdf_main_font(pdf_path) -> str:
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    count = {}
    with fitz.open(str(pdf_path)) as d:
        for page in d:
            for b in page.get_text("dict")["blocks"]:
                for line in b.get("lines", []):
                    for sp in line["spans"]:
                        f = _clean_font(sp["font"])
                        if f and "symbol" not in f.lower():
                            count[f] = count.get(f, 0) + len(sp["text"])
    return max(count, key=count.get) if count else "Calibri"


def fix_converted(path: Path, pdf_path: Path):
    """Repair pdf2docx output: real font names instead of blank/PostScript ones, and valid hyperlinks
    (pdf2docx nests w:hyperlink inside w:r, which LibreOffice/Word drop)."""
    doc = docx.Document(str(path))
    main_font = _pdf_main_font(pdf_path)
    for rf in doc.element.iter(qn("w:rFonts")):
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            v = rf.get(qn(attr))
            if v is None and attr != "w:ascii":
                continue
            rf.set(qn(attr), _clean_font(v) or main_font)
    for h in list(doc.element.iter(qn("w:hyperlink"))):
        parent = h.getparent()
        if parent is None or parent.tag != qn("w:r"):
            continue
        prpr = parent.find(qn("w:rPr"))
        for r in h.iter(qn("w:r")):
            old = r.find(qn("w:rPr"))
            if old is not None:
                r.remove(old)
            if prpr is not None:
                r.insert(0, copy.deepcopy(prpr))
        parent.addnext(h)
        if not any(c.tag in TEXT_TAGS for c in parent):
            parent.getparent().remove(parent)
    doc.save(str(path))
