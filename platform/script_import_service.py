"""Import a storyboard script from an uploaded file.

Supported formats:
  - .md / .markdown / .txt   plain text (used as-is)
  - .csv                     turned into a Markdown table
  - .docx                    Word document: paragraphs + tables -> Markdown

The result is a Markdown string that the shotboard parser understands, so
the user can skip the DeepSeek step and upload a script they already have.
"""

import csv
import io
import os

TEXT_EXT = {".md", ".markdown", ".txt", ".text", ".log"}
CSV_EXT = {".csv"}
DOCX_EXT = {".docx"}
SUPPORTED_EXT = TEXT_EXT | CSV_EXT | DOCX_EXT


class ImportError_(Exception):
    """Raised when the uploaded file cannot be turned into a script."""


def _decode(raw):
    """Decode bytes, trying UTF-8 first and then the common Chinese encodings."""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _csv_to_markdown(text):
    """Convert a CSV file into a Markdown table."""
    try:
        sample = text[:4096]
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except Exception:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    table = [[(c or "").strip().replace("|", "\\|") for c in r] + [""] * (width - len(r))
             for r in rows]
    lines = ["| " + " | ".join(table[0]) + " |",
             "| " + " | ".join(["---"] * width) + " |"]
    for row in table[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _docx_to_markdown(raw):
    """Extract paragraphs and tables from a Word document as Markdown."""
    try:
        import docx  # python-docx
    except ImportError:
        raise ImportError_("服务器缺少 python-docx，无法读取 .docx，请改用 .md / .txt / .csv")

    try:
        document = docx.Document(io.BytesIO(raw))
    except Exception as exc:
        raise ImportError_(f"无法读取 Word 文档：{exc}")

    parts = []

    # Tables first: a storyboard sheet is usually a table, and paragraphs
    # that come before it are just titles.
    for table in document.tables:
        rows = []
        for row in table.rows:
            cells = [(c.text or "").strip().replace("|", "\\|") for c in row.cells]
            if any(cells):
                rows.append(cells)
        if not rows:
            continue
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        parts.append("| " + " | ".join(rows[0]) + " |")
        parts.append("| " + " | ".join(["---"] * width) + " |")
        for row in rows[1:]:
            parts.append("| " + " | ".join(row) + " |")
        parts.append("")

    for paragraph in document.paragraphs:
        text = (paragraph.text or "").strip()
        if not text:
            continue
        style = (paragraph.style.name or "").lower()
        if style.startswith("heading"):
            level = "".join(ch for ch in style if ch.isdigit())
            try:
                level = str(min(int(level or "1"), 6))
            except ValueError:
                level = "1"
            parts.append(f"{'#' * int(level)} {text}")
        else:
            parts.append(text)
        parts.append("")

    return "\n".join(parts).strip()


def import_script(filename, raw):
    """Turn an uploaded file into a Markdown storyboard script.

    Returns (markdown_text, detected_format).
    """
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in SUPPORTED_EXT:
        raise ImportError_(
            "不支持的文件格式。可上传：" +
            "、".join(sorted(e.strip(".") for e in SUPPORTED_EXT))
        )
    if not raw:
        raise ImportError_("文件是空的")

    if ext in DOCX_EXT:
        return _docx_to_markdown(raw), "docx"
    text = _decode(raw)
    if ext in CSV_EXT:
        md = _csv_to_markdown(text)
        if not md:
            raise ImportError_("CSV 里没有可用的数据")
        return md, "csv"
    return text.strip(), ext.lstrip(".")
