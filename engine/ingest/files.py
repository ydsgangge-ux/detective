from __future__ import annotations

import io
from pathlib import Path


class UnsupportedFileType(ValueError):
    pass


def extract_text_from_bytes(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".md", ".csv", ".json"}:
        for encoding in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", errors="replace")
    if suffix == ".pdf":
        try:
            import pymupdf  # type: ignore
        except ImportError as exc:
            raise UnsupportedFileType("pdf_parser_unavailable") from exc
        document = pymupdf.open(stream=data, filetype="pdf")
        pages = [page.get_text("text") for page in document]
        document.close()
        return "\n\n".join(pages)
    if suffix == ".docx":
        from docx import Document
        document = Document(io.BytesIO(data))
        parts = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
        return "\n".join(parts)
    raise UnsupportedFileType(suffix or "unknown")
