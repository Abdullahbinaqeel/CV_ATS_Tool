"""Text extraction from uploaded files."""
import io
from pathlib import Path

def extract_text(name: str, data: bytes) -> str:
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF
        with fitz.open(stream=data, filetype="pdf") as doc:
            return "\n".join(page.get_text("text") for page in doc).strip()
    if ext == ".docx":
        import docx
        d = docx.Document(io.BytesIO(data))
        lines = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                lines.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(lines).strip()
    if ext in (".txt", ".md", ""):
        return data.decode("utf-8", errors="replace").strip()
    raise ValueError(f"Unsupported file type: {ext} (use PDF, DOCX, TXT or MD)")
