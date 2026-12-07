"""PDF to PNG page rendering."""

import base64
import os

import fitz  # PyMuPDF

from . import config


def render_pdf(pdf_path, out_dir, scale=2.5, prefix="page", project_id=None):
    """Render every page of a PDF to PNG. Returns a list of page dicts."""
    # Only wipe the pages of this run — never the whole folder.  The folder
    # may hold the pictures of other books (or the sub-folders of other
    # books), and deleting it would throw their files away.
    if os.path.isdir(out_dir):
        for name in os.listdir(out_dir):
            path = os.path.join(out_dir, name)
            if (os.path.isfile(path) and name.lower().endswith(".png")
                    and name.startswith(prefix)):
                try:
                    os.remove(path)
                except OSError:
                    pass
    os.makedirs(out_dir, exist_ok=True)

    doc = fitz.open(pdf_path)
    pages = []
    try:
        zoom = fitz.Matrix(scale, scale)
        for index, page in enumerate(doc):
            pix = page.get_pixmap(matrix=zoom, alpha=False)
            name = f"{prefix}{index + 1:02d}.png"
            path = os.path.join(out_dir, name)
            pix.save(path)
            # The page also goes to the object storage, so the server
            # disk does not fill up with page pictures.
            try:
                from . import storage_service
                storage_service.upload(path, project_id)
            except Exception:
                pass
            rect = page.rect
            # The URL carries the book, so one book never loads the pages
            # of another one.
            url = (f"/files/pages/{project_id}/{name}" if project_id
                   else f"/files/pages/{name}")
            pages.append({
                "index": index + 1,
                "file": name,
                "url": url,
                "width": pix.width,
                "height": pix.height,
                "page_width": round(rect.width, 2),
                "page_height": round(rect.height, 2),
                "text": (page.get_text() or "").strip(),
            })
    finally:
        doc.close()
    return pages


def extract_text(pdf_path):
    """Return the full plain text of a PDF, page by page."""
    doc = fitz.open(pdf_path)
    try:
        return [(page.get_text() or "").strip() for page in doc]
    finally:
        doc.close()


def page_images(pdf_path, max_width=1024, max_pages=30):
    """Render the PDF pages as downscaled JPEG data URIs.

    These are handed to a vision model so it can actually look at the
    illustrations instead of guessing from the text alone.  JPEG keeps the
    request small (a PNG of the same page is ~4x heavier), and the pages
    are scaled down so a 30 page book still fits in one request.
    """
    out = []
    doc = fitz.open(pdf_path)
    try:
        for index, page in enumerate(doc):
            if index >= max_pages:
                break
            rect = page.rect
            width = rect.width or 1
            zoom = min(max_width / width, 2.0)
            zoom = max(zoom, 0.3)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            try:
                blob = pix.tobytes("jpg", jpg_quality=88)
                mime = "image/jpeg"
            except Exception:
                blob = pix.tobytes("png")
                mime = "image/png"
            out.append(f"data:{mime};base64," + base64.b64encode(blob).decode())
    finally:
        doc.close()
    return out
