"""绘本 AI 创作平台 - FastAPI backend."""

import io
import os
import re
import shutil
import threading
import traceback
import uuid
import zipfile

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from urllib.parse import quote
from typing import List

from . import config
from . import auth_service
from . import project_service
from . import conversation_service
from . import pdf_export_service as pdf_export
from . import storage_service
from .apiclient import APIError
from .image_service import generate_image
from .montage_service import montage, stitch
from .pdf_service import render_pdf
from . import video_service
from . import shotboard_service
from .shotboard_service import parse_storyboard
from .shotboard_service import script_columns
from .shotboard_service import delete_shot_rows
from .shotboard_service import add_blank_shot_row
from .shotboard_service import update_shot_cell
from .shotboard_service import replace_shot_table
from .shotboard_service import normalize_rows
from .shotboard_service import FIELDS as shotboard_fields
from .script_import_service import ImportError_ as ScriptImportError
from .script_import_service import import_script
from . import script_version_service as script_versions
from .storyboard_service import build_storyboard
from . import share_service

app = FastAPI(title="绘本 AI 创作平台", version="1.0")

# Bumped whenever the shape of the session changes.  A client that sends a
# different value is running an older build and is not allowed to save.
SESSION_SCHEMA = "v31-ws-tabs"

# In-memory cache for the current project (single-user local tool).
# It is keyed by project id, so switching books never shows the files of
# another book.
STATE = {}
# Re-entrant: some helpers are called while the lock is already held.
STATE_LOCK = threading.RLock()


def _state_for(project_id=None):
    """The in-memory cache of one book."""
    key = project_id or ""
    with STATE_LOCK:
        return STATE.setdefault(key, {
            "pdf": None,          # dict: {name, path}
            "pages": [],          # list of page dicts
            "generated": [],      # list of generated image dicts
            "montages": [],       # list of montage dicts
            "stitches": [],       # list of stitched (joined) pictures
            "storyboard": None,   # markdown string
        })

@app.on_event("startup")
def _startup():
    """Make sure there is an admin account and at least one book."""
    try:
        auth_service.ensure_admin()
    except Exception:
        traceback.print_exc()
    try:
        if not project_service.list_projects():
            project_service.create_project(project_service.DEFAULT_PROJECT_NAME)
    except Exception:
        traceback.print_exc()


def _err(exc, status=500):
    detail = str(exc)
    if isinstance(exc, APIError):
        status = 502
    return JSONResponse(status_code=status, content={"error": detail})


def current_pdf(project_id=None):
    """Return the current PDF record, restoring it if needed.

    The PDF lives in the uploads folder, so it survives a server restart.
    Only the pointer to it was in memory, which made every later request
    fail with "请先上传 PDF" until the user uploaded the file again.
    """
    state = _state_for(project_id)
    with STATE_LOCK:
        pdf = state["pdf"]
    if pdf and os.path.exists(pdf.get("path", "")):
        return pdf

    session = config.load_session(project_id)
    pdf = session.get("pdf")
    if pdf and os.path.exists(pdf.get("path", "")):
        with STATE_LOCK:
            state["pdf"] = pdf
        return pdf

    # Last resort: the uploads folder still holds the PDF, so recover the
    # most recent one from disk.
    pdf = _newest_uploaded_pdf(project_id)
    if pdf:
        with STATE_LOCK:
            state["pdf"] = pdf
        session = config.load_session(project_id)
        session["pdf"] = pdf
        config.save_session(session, project_id)
    return pdf


def _newest_uploaded_pdf(project_id=None):
    """Find the most recently uploaded PDF of this book on disk."""
    folder = config.project_uploads_dir(project_id)
    try:
        candidates = [
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.lower().endswith(".pdf")
        ]
    except OSError:
        return None
    if not candidates:
        return None
    path = max(candidates, key=os.path.getmtime)
    return {"name": os.path.basename(path).split("_", 1)[-1], "path": path}


def _pages_on_disk(pages_dir=None, project_id=None):
    """Rebuild the page list from the PNGs already rendered to disk.

    Used when the session has no page record (e.g. the server was restarted
    after the pages were rendered) so the user does not have to re-upload.
    """
    pages_dir = pages_dir or config.PAGES_DIR
    try:
        names = sorted(
            n for n in os.listdir(pages_dir)
            if n.lower().endswith(".png")
        )
    except OSError:
        return []
    pages = []
    for index, name in enumerate(names, 1):
        path = os.path.join(pages_dir, name)
        try:
            import fitz  # PyMuPDF, only needed for the pixel size

            with fitz.open(path) as img:
                rect = img[0].rect
                width, height = img[0].get_pixmap().width, img[0].get_pixmap().height
            page_w, page_h = round(rect.width, 2), round(rect.height, 2)
        except Exception:
            width = height = 0
            page_w = page_h = 0
        pages.append({
            "index": index,
            "file": name,
            "url": (f"/files/pages/{project_id}/{name}" if project_id
                    else f"/files/pages/{name}"),
            "width": width,
            "height": height,
            "page_width": page_w,
            "page_height": page_h,
            "text": "",
        })
    return pages


# --------------------------------------------------------------------------
# Static files
# --------------------------------------------------------------------------


def _split_book_file(name):
    """Split "<book>/<file>" into (book, file); the book may be empty.

    The name of a file may carry the book it belongs to, so one book
    never sees the files of another one.
    """
    parts = name.split("/")
    if len(parts) > 1:
        return parts[0], "/".join(parts[1:])
    return "", name


def _serve_book_file(request, folder, name, kind_label="文件"):
    """Send one file of a book, when the caller may see that book.

    When the CDN is used the file is fetched from the edge instead of
    from this server — that keeps a worker free and saves the
    server's bandwidth.  The redirect goes to a signed address, so the
    file still cannot be downloaded by anyone who does not have the
    link.
    """
    book, rest = _split_book_file(name)
    require_project_access(request, book)
    base = os.path.join(folder, book) if book else folder
    path = os.path.normpath(os.path.join(base, rest))
    if not path.startswith(os.path.normpath(folder)):
        raise HTTPException(400, "非法路径")
    # The CDN has the file, so the browser can get it from there.
    key = storage_service.cos_key(path, book)
    if storage_service.cdn_enabled() and storage_service.in_cos(key):
        signed = storage_service.cdn_url(key)
        if signed:
            return RedirectResponse(url=signed, status_code=302)
    if not os.path.isfile(path):
        # Not on the disk: it may be in the object storage.
        if not storage_service.download(path, book):
            raise HTTPException(404, f"{kind_label}不存在")
    return FileResponse(path)


@app.get("/files/pages/{name:path}")
def serve_page(request: Request, name: str):
    """Serve a page image of a book."""
    return _serve_book_file(request, config.PAGES_DIR, name, "页面")

@app.get("/files/generated/{name:path}")
def serve_generated(request: Request, name: str):
    """Serve a generated image of a book."""
    return _serve_book_file(request, config.GENERATED_DIR, name, "图片")


@app.get("/files/videos/{name:path}")
def serve_video(request: Request, name: str):
    """Serve a generated video of a book."""
    return _serve_book_file(request, config.VIDEOS_DIR, name, "视频")


@app.get("/view/{kind}/{name:path}")
def view_image(request: Request, kind: str, name: str):
    """Open an image in the zoomable viewer page."""
    folders = {
        "generated": config.GENERATED_DIR,
        "pages": config.PAGES_DIR,
        "uploads": config.UPLOAD_DIR,
        "script_refs": config.SCRIPT_REFS_DIR,
        "montages": config.MONTAGE_DIR,
    }
    folder = folders.get(kind)
    if not folder:
        raise HTTPException(404, "未知的图片类型")
    book, _ = _split_book_file(name)
    require_project_access(request, book)
    # A name may carry the book it belongs to: "<project>/<file>".
    parts = name.split("/")
    if len(parts) > 1:
        base = os.path.join(folder, parts[0])
        safe = os.path.basename("/".join(parts[1:]))
    else:
        base = folder
        safe = os.path.basename(name)
    if not os.path.isfile(os.path.join(base, safe)):
        raise HTTPException(404, "图片不存在")
    return RedirectResponse(
        url=f"/static/viewer.html?src=/files/{kind}/{quote(name)}",
        status_code=302,
    )


@app.get("/files/montages/{name:path}")
def serve_montage(request: Request, name: str):
    """Serve a nine-grid picture of a book."""
    return _serve_book_file(request, config.MONTAGE_DIR, name, "拼图")


@app.get("/files/uploads/{name:path}")
def serve_upload(request: Request, name: str):
    """Serve an uploaded picture of a book."""
    return _serve_book_file(request, config.UPLOAD_DIR, name, "图片")


@app.get("/files/script_refs/{name:path}")
def serve_script_ref(request: Request, name: str):
    """Serve a reference picture of a book."""
    return _serve_book_file(request, config.SCRIPT_REFS_DIR, name, "图片")


# --------------------------------------------------------------------------
# 1. PDF -> PNG
# --------------------------------------------------------------------------


@app.post("/api/pdf/upload")
async def upload_pdf(request: Request, file: UploadFile = File(...),
                     scale: float = Form(2.5),
                     project_id: str = Form("")):
    require_admin(request)
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "请上传 PDF 文件")

    project_id = project_id or _project_id_from(request)
    safe = os.path.basename(file.filename)
    dest = os.path.join(config.project_uploads_dir(project_id),
                        f"{uuid.uuid4().hex[:8]}_{safe}")
    with open(dest, "wb") as fh:
        shutil.copyfileobj(file.file, fh)

    try:
        pages = render_pdf(dest, config.project_pages_dir(project_id),
                           scale=scale, project_id=project_id)
    except Exception as exc:
        raise HTTPException(400, f"PDF 解析失败: {exc}") from None

    # The page images live in the folder of this book; the URL says so.
    pages = _with_page_urls(pages, project_id)

    # The pictures that were put in by hand are kept: a new PDF does not
    # throw them away.
    pages = _keep_uploaded_pages(project_id, pages)

    with STATE_LOCK:
        state = _state_for(project_id)
        state["pdf"] = {"name": safe, "path": dest}
        state["pages"] = pages
        state["generated"] = []
        state["montages"] = []
        state["storyboard"] = None

    # Remember the PDF so it survives a server restart.
    session = config.load_session(project_id)
    session["pdf"] = {"name": safe, "path": dest}
    session["pages"] = pages
    session = config.save_session(session, project_id)

    return {"pdf": safe, "pages": pages, "count": len(pages),
            "rev": int(session.get("rev") or 0)}


def _keep_uploaded_pages(project_id, new_pages):
    """Put the pictures that were uploaded by hand back into the list.

    A new PDF replaces the pages that came from the old one, but the
    pictures the user added by hand belong to the book and stay.
    """
    with STATE_LOCK:
        old = list(_state_for(project_id)["pages"])
    if not old:
        session = config.load_session(project_id)
        old = list(session.get("pages") or [])
    kept = [p for p in old
            if str(p.get("file") or "").startswith("upload_")]
    if not kept:
        return new_pages
    files = {p.get("file") for p in new_pages}
    for index, page in enumerate(kept, 1):
        if page.get("file") in files:
            continue
        new_pages.append(page)
    for index, page in enumerate(new_pages, 1):
        page["index"] = index
    return new_pages


@app.post("/api/pages/split")
async def split_page(request: Request, payload: dict):
    """Cut one page picture into two or three pieces.

    A book page often holds two or three pictures side by side.  This
    cuts the page into that many parts, so every part can be used on its
    own later.
    """
    project_id = _project_id_from(request, payload)
    require_admin(request)
    name = os.path.basename(str(payload.get("file") or ""))
    if not name:
        raise HTTPException(400, "缺少页面文件名")
    try:
        parts = int(payload.get("parts") or 2)
    except (TypeError, ValueError):
        raise HTTPException(400, "份数不对") from None
    if parts not in (2, 3):
        raise HTTPException(400, "只能分成 2 份或 3 份")

    folder = config.project_pages_dir(project_id)
    path = os.path.join(folder, name)
    if not os.path.isfile(path):
        raise HTTPException(404, "页面不存在")

    try:
        from PIL import Image
    except ImportError:
        raise HTTPException(500, "服务器缺少图片处理库") from None

    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            width, height = im.size
            # Cut across the short side: a book page is wider than it is
            # tall, so the parts are cut side by side.
            vertical = height > width
            made = []
            for i in range(parts):
                if vertical:
                    box = (0, round(height * i / parts),
                           width, round(height * (i + 1) / parts))
                else:
                    box = (round(width * i / parts), 0,
                           round(width * (i + 1) / parts), height)
                part = im.crop(box)
                safe = (f"split_{uuid.uuid4().hex[:8]}_"
                        f"{i + 1}_{os.path.splitext(name)[0]}.png")
                out = os.path.join(folder, safe)
                part.save(out, "PNG")
                made.append(safe)
    except Exception as exc:
        raise HTTPException(400, f"裁剪失败: {exc}") from None

    # The new pictures go to the object storage as well.
    for safe in made:
        try:
            storage_service.upload(os.path.join(folder, safe), project_id)
        except Exception:
            pass

    added = [_page_from_file(safe, os.path.join(folder, safe), project_id)
             for safe in made]
    # The pieces go right behind the page they were cut from.
    pages = _merge_pages(project_id, added, after=name)
    return {"ok": True, "added": added, "pages": pages,
            "rev": _save_pages(project_id, pages)}


@app.post("/api/pages/crop")
async def crop_page(request: Request, payload: dict):
    """Cut a page picture by hand — the user drags a box over it.

    The box is sent as four numbers between 0 and 1 (the four sides of the
    box, as a part of the picture), so the same box works whatever size
    the picture is.  The cropped picture replaces the old one, so the
    page list keeps its length and the order of the pages stays the
    same.
    """
    project_id = _project_id_from(request, payload)
    require_admin(request)
    name = os.path.basename(str(payload.get("file") or ""))
    if not name:
        raise HTTPException(400, "缺少页面文件名")

    try:
        from PIL import Image
    except ImportError:
        raise HTTPException(500, "服务器缺少图片处理库") from None

    folder = config.project_pages_dir(project_id)
    path = os.path.join(folder, name)
    if not os.path.isfile(path):
        raise HTTPException(404, "页面不存在")

    box = _crop_box(payload)
    if box is None:
        raise HTTPException(400, "裁剪框不对")

    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            width, height = im.size
            left, top, right, bottom = box
            # The box is a part of the picture, so it is turned into
            # pixels here.  The edges are kept inside the picture.
            x0 = max(0, min(width - 1, round(width * left)))
            y0 = max(0, min(height - 1, round(height * top)))
            x1 = max(x0 + 1, min(width, round(width * right)))
            y1 = max(y0 + 1, min(height, round(height * bottom)))
            cropped = im.crop((x0, y0, x1, y1))
            cropped.save(path, "PNG")
            new_w, new_h = cropped.size
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"裁剪失败: {exc}") from None

    # The cropped picture goes to the object storage as well.
    try:
        storage_service.upload(path, project_id)
    except Exception:
        pass

    # The page keeps its place in the list; only its shape changed.
    pages = _merge_pages(project_id, [])
    for page in pages:
        if page.get("file") == name:
            page["width"] = new_w
            page["height"] = new_h
            # The shape of the PDF page is not the shape of the picture
            # any more, so the old numbers are thrown away.
            page["page_width"] = 0.0
            page["page_height"] = 0.0
    # The URL carries the time the file was written, so the browser
    # shows the cropped picture and not the one it had cached.
    pages = _with_page_urls(pages, project_id)
    return {"ok": True, "file": name, "width": new_w, "height": new_h,
            "pages": pages, "rev": _save_pages(project_id, pages)}


def _crop_box(payload):
    """The box the user dragged, as four numbers between 0 and 1.

    Returns None when the box is missing or too small to be useful.
    """
    raw = payload.get("box") or payload.get("crop")
    if isinstance(raw, dict):
        values = [raw.get("left"), raw.get("top"),
                  raw.get("right"), raw.get("bottom")]
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        values = list(raw)
    else:
        values = [payload.get("left"), payload.get("top"),
                  payload.get("right"), payload.get("bottom")]
    try:
        left, top, right, bottom = [float(v) for v in values]
    except (TypeError, ValueError):
        return None
    left, right = sorted((left, right))
    top, bottom = sorted((top, bottom))
    left = max(0.0, min(1.0, left))
    right = max(0.0, min(1.0, right))
    top = max(0.0, min(1.0, top))
    bottom = max(0.0, min(1.0, bottom))
    # A box that is too small would give a picture of one pixel.
    if right - left < 0.02 or bottom - top < 0.02:
        return None
    return left, top, right, bottom


@app.post("/api/pages/stitch")
async def stitch_pages(request: Request, payload: dict):
    """Join several page pictures into ONE picture.

    The user picks the pages they want (in the order they want them) and
    they are stitched edge to edge, so the result reads as one continuous
    picture again — the whole book, or one spread.

    The stitched picture is kept in the montages folder of this book and
    is remembered, so step 3 can generate the script from it.
    """
    project_id = _project_id_from(request, payload)
    require_admin(request)
    files = payload.get("files") or []
    if not files:
        raise HTTPException(400, "请先选择要拼接的图片")
    mode = payload.get("mode") or "vertical"
    if mode not in ("vertical", "horizontal", "grid"):
        raise HTTPException(400, "拼接方式不对")
    labels = payload.get("labels") or []

    # Only pictures that really belong to this book may be stitched.
    pages_dir = config.project_pages_dir(project_id)
    gen_dir = config.project_generated_dir(project_id)
    resolved = []
    for name in files:
        base = os.path.basename(str(name or ""))
        if not base:
            continue
        for folder in (pages_dir, gen_dir):
            path = os.path.join(folder, base)
            if os.path.isfile(path):
                resolved.append(path)
                break
    if not resolved:
        raise HTTPException(404, "选中的图片都不存在")

    try:
        item = stitch(resolved, mode=mode, labels=labels,
                      project_id=project_id,
                      out_dir=config.project_montages_dir(project_id))
    except Exception as exc:
        return _err(exc, 400)

    with STATE_LOCK:
        state = _state_for(project_id)
        state["montages"] = [m for m in state["montages"]
                             if m.get("file") != item["file"]]
        state["montages"].append(item)
        current = list(state["montages"])

    # Remember it in the session, so the script step can find it again
    # after a page refresh.
    session = config.load_session(project_id)
    stitches = list(session.get("stitches") or [])
    stitches = [s for s in stitches if s.get("file") != item["file"]]
    stitches.append(item)
    session["stitches"] = stitches
    session = config.save_session(session, project_id)

    return {"stitch": item, "stitches": current,
            "rev": int(session.get("rev") or 0)}


@app.get("/api/pages/stitch")
def list_stitches(request: Request):
    """The stitched pictures of this book."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    session = config.load_session(project_id)
    stitches = list(session.get("stitches") or [])
    with STATE_LOCK:
        state = _state_for(project_id)
        state["stitches"] = stitches
    return {"stitches": stitches}


@app.delete("/api/pages/stitch/{name}")
def delete_stitch(request: Request, name: str):
    """Remove one stitched picture."""
    project_id = _project_id_from(request)
    require_admin(request)
    base = os.path.basename(name)
    path = os.path.join(config.project_montages_dir(project_id), base)
    if os.path.isfile(path):
        os.remove(path)
        try:
            storage_service.remove(path, project_id)
        except Exception:
            pass
    session = config.load_session(project_id)
    session["stitches"] = [s for s in (session.get("stitches") or [])
                            if s.get("file") != base]
    session = config.save_session(session, project_id)
    with STATE_LOCK:
        _state_for(project_id)["stitches"] = session["stitches"]
    return {"ok": True, "stitches": session["stitches"],
            "rev": int(session.get("rev") or 0)}


@app.post("/api/pages/upload")
async def upload_pages(request: Request,
                       files: List[UploadFile] = File(...),
                       project_id: str = Form("")):
    """Add pictures to the page list of a book.

    The pages of a PDF are PNG files; a book may also hold pictures that
    were put in by hand.  Both live in the same folder, so the later
    steps (the workspaces, the storyboard) can use them all the same.
    """
    project_id = project_id or _project_id_from(request)
    require_admin(request)
    folder = config.project_pages_dir(project_id)
    os.makedirs(folder, exist_ok=True)

    saved = []
    for file in files or []:
        name = os.path.basename(file.filename or "")
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXT:
            raise HTTPException(400, f"不支持的图片格式：{name or '(空)'}")
        raw = await file.read()
        if not raw:
            continue
        safe = f"upload_{uuid.uuid4().hex[:8]}_{os.path.splitext(name)[0]}{ext}"
        path = os.path.join(folder, safe)
        with open(path, "wb") as fh:
            fh.write(raw)
        # The picture also goes to the object storage.
        try:
            storage_service.upload(path, project_id)
        except Exception:
            pass
        saved.append(_page_from_file(safe, path, project_id))

    if not saved:
        raise HTTPException(400, "没有收到图片")

    pages = _merge_pages(project_id, saved)
    return {"pages": pages, "added": len(saved),
            "rev": _save_pages(project_id, pages)}


@app.delete("/api/pages/{name}")
def delete_page(request: Request, name: str):
    """Remove one page picture from a book."""
    project_id = _project_id_from(request)
    require_admin(request)
    base = os.path.basename(name)
    path = os.path.join(config.project_pages_dir(project_id), base)
    if not os.path.isfile(path):
        raise HTTPException(404, "页面不存在")
    os.remove(path)
    # Also remove it from the object storage.
    try:
        storage_service.remove(path, project_id)
    except Exception:
        pass
    pages = _merge_pages(project_id, [], drop=base)
    return {"ok": True, "pages": pages,
            "rev": _save_pages(project_id, pages)}


def _page_from_file(name, path, project_id):
    """Build the record of one page picture."""
    width = height = 0
    page_w = page_h = 0.0
    try:
        from PIL import Image
        with Image.open(path) as im:
            width, height = im.size
    except Exception:
        pass
    try:
        import fitz  # PyMuPDF, only needed for the pixel size
        with fitz.open(path) as img:
            page_w = round(img[0].rect.width, 2)
            page_h = round(img[0].rect.height, 2)
    except Exception:
        pass
    return {
        "index": 0,
        "file": name,
        "url": f"/files/pages/{project_id}/{name}",
        "width": width,
        "height": height,
        "page_width": page_w,
        "page_height": page_h,
        "text": "",
    }


def _merge_pages(project_id, added, drop=None, after=None):
    """The pages of a book: the old ones, minus the deleted one, plus the new.

    `after` is the file name of a page; the new pages are put right behind
    it, so the pieces of a cut page stay together with it.
    """
    with STATE_LOCK:
        old = list(_state_for(project_id)["pages"])
    if not old:
        session = config.load_session(project_id)
        old = list(session.get("pages") or [])
    if drop:
        old = [p for p in old if p.get("file") != drop]
    files = {p.get("file") for p in old}
    fresh = []
    for page in added or []:
        if page.get("file") in files:
            continue
        fresh.append(page)
        files.add(page.get("file"))
    if fresh and after:
        # Put the new pages right behind the page they were cut from.
        at = 0
        for i, page in enumerate(old):
            if page.get("file") == after:
                at = i + 1
                break
        old[at:at] = fresh
    else:
        old.extend(fresh)
    # The numbers are handed out again, in the order the pages are shown.
    for index, page in enumerate(old, 1):
        page["index"] = index
    return old


def _save_pages(project_id, pages):
    """Keep the page list of a book and return the new revision."""
    with STATE_LOCK:
        _state_for(project_id)["pages"] = pages
    session = config.load_session(project_id)
    session["pages"] = pages
    session = config.save_session(session, project_id)
    return int(session.get("rev") or 0)


@app.get("/api/pages")
def list_pages(request: Request):
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    with STATE_LOCK:
        pages = list(_state_for(project_id)["pages"])
    if pages:
        return {"pages": _with_page_urls(pages, project_id)}

    # Fall back to the persisted copy (e.g. after a server restart).
    session = config.load_session(project_id)
    pages = session.get("pages") or []
    if not pages:
        # Last resort: rebuild from the PNGs that are still on disk.
        pages = _pages_on_disk(config.project_pages_dir(project_id),
                               project_id)
        if pages:
            session["pages"] = pages
            config.save_session(session, project_id)
    pages = _with_page_urls(pages, project_id)
    if pages:
        with STATE_LOCK:
            _state_for(project_id)["pages"] = pages
    return {"pages": pages}


def _with_page_urls(pages, project_id):
    """Give every page the URL of this book's folder.

    The URL carries the time the file was last written, so the browser
    shows the new picture when a page is cropped in place — the name of
    the file stays the same, so the browser would otherwise keep the
    old one.
    """
    folder = config.project_pages_dir(project_id)
    for page in pages or []:
        if isinstance(page, dict) and page.get("file"):
            page["url"] = (f"/files/pages/{project_id}/{page['file']}" if project_id
                           else f"/files/pages/{page['file']}")
            version = _file_version(os.path.join(folder, page["file"]))
            if version:
                page["url"] += f"?v={version}"
    return pages or []


def _file_version(path):
    """A short id of the content of a file, or "" when it is not there.

    It changes whenever the file is written, so a picture that was
    changed in place is not served from the browser's cache.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return ""
    return f"{int(stat.st_mtime)}-{stat.st_size}"


@app.post("/api/pages/rerender")
def rerender_pages(request: Request, scale: float = 2.5):
    project_id = _project_id_from(request)
    require_admin(request)
    pdf = current_pdf(project_id)
    if not pdf:
        raise HTTPException(400, "请先上传 PDF")
    try:
        pages = render_pdf(pdf["path"], config.project_pages_dir(project_id),
                           scale=scale, project_id=project_id)
    except Exception as exc:
        raise HTTPException(400, f"渲染失败: {exc}") from None
    pages = _with_page_urls(pages, project_id)
    # The pictures that were put in by hand are kept.
    pages = _keep_uploaded_pages(project_id, pages)
    with STATE_LOCK:
        _state_for(project_id)["pages"] = pages
    session = config.load_session(project_id)
    session["pages"] = pages
    session = config.save_session(session, project_id)
    return {"pages": pages, "rev": int(session.get("rev") or 0)}


# --------------------------------------------------------------------------
# Saved prompt presets
# --------------------------------------------------------------------------


@app.get("/api/prompts")
def list_prompts(request: Request):
    require_user(request)
    return {"prompts": config.load_saved_prompts()}


@app.post("/api/prompts")
def create_prompt(request: Request, payload: dict):
    require_admin(request)
    name = (payload.get("name") or "").strip()
    content = (payload.get("content") or "").strip()
    if not name or not content:
        raise HTTPException(400, "名称和内容不能为空")
    items = config.load_saved_prompts()
    item = {
        "id": uuid.uuid4().hex[:10],
        "name": name,
        "content": content,
        "scope": payload.get("scope") or "charsheet",
    }
    items.append(item)
    config.save_saved_prompts(items)
    return {"prompt": item, "prompts": items}


@app.delete("/api/prompts/{prompt_id}")
def delete_prompt(request: Request, prompt_id: str):
    require_admin(request)
    items = config.load_saved_prompts()
    items = [p for p in items if p.get("id") != prompt_id]
    config.save_saved_prompts(items)
    return {"prompts": items}


# --------------------------------------------------------------------------
# 2 & 4. Image generation (character sheets / storyboard frames)
# --------------------------------------------------------------------------


@app.post("/api/generate")
def api_generate(request: Request, payload: dict):
    require_admin(request)
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "提示词不能为空")

    refs = payload.get("refs") or []
    if isinstance(refs, str):
        refs = [refs]
    size = payload.get("size") or "16:9"
    model = payload.get("model") or None
    count = int(payload.get("count") or 1)
    project_id = payload.get("project_id") or ""

    results = []
    for _ in range(count):
        try:
            item = generate_image(prompt, refs=refs, size=size, model=model,
                                  project_id=project_id,
                                  out_dir=config.project_generated_dir(project_id))
        except Exception as exc:
            traceback.print_exc()
            return _err(exc)
        results.append(item)
        item["project"] = project_id
        item["url"] = (f"/files/generated/{project_id}/{item['file']}"
                       if project_id else item["url"])
        with STATE_LOCK:
            _state_for(project_id)["generated"].append(item)
        config.record_generated(item, project_id)

    with STATE_LOCK:
        current = list(_state_for(project_id)["generated"])
    return {"results": results, "generated": current}


def scan_generated(project_id=None):
    """Rebuild the generated-image list from disk (used after a restart).

    Only the folder of this book is scanned, so a book never sees the
    pictures of another one.
    """
    items = []
    meta = config.load_generated_meta(project_id)
    folder = config.project_generated_dir(project_id)
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        if not name.lower().endswith(".png"):
            continue
        path = os.path.join(folder, name)
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            continue
        saved = meta.get(name, {})
        items.append({
            "file": name,
            "path": path,
            "url": (f"/files/generated/{project_id}/{name}" if project_id
                    else f"/files/generated/{name}"),
            "task_id": saved.get("task_id", ""),
            "prompt": saved.get("prompt", ""),
            "refs": saved.get("refs", []),
            "model": saved.get("model", config.IMAGE_MODEL),
            "size": saved.get("size", ""),
            "project": project_id or "",
            "_mtime": stamp,
        })
    items.sort(key=lambda i: i.get("_mtime", 0))
    for item in items:
        item.pop("_mtime", None)
    return items


@app.get("/api/generated")
def list_generated(request: Request):
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    # Always read from the folder of this book, so a book only ever sees
    # its own pictures.
    items = scan_generated(project_id)
    with STATE_LOCK:
        _state_for(project_id)["generated"] = items
    return {"generated": items}


@app.delete("/api/generated/{name}")
def delete_generated(name: str, request: Request):
    project_id = _project_id_from(request)
    require_admin(request)
    with STATE_LOCK:
        state = _state_for(project_id)
        state["generated"] = [g for g in state["generated"] if g["file"] != name]
    path = os.path.join(config.project_generated_dir(project_id), name)
    if os.path.exists(path):
        os.remove(path)
    # Also remove it from the object storage.
    try:
        storage_service.remove(path, project_id)
    except Exception:
        pass
    config.forget_generated(name, project_id)
    return {"ok": True}


# --------------------------------------------------------------------------
# Batch download
# --------------------------------------------------------------------------

def _safe_stem(name: str) -> str:
    """Turn a generated file name into a readable, filesystem-safe stem."""
    stem = os.path.splitext(os.path.basename(name))[0]
    # Pull a leading shot label out of the prompt, e.g. "SH01" / "SH01_..." .
    return re.sub(r"[^0-9A-Za-z_.\-一-鿿]+", "_", stem)[:80] or "image"


def _entry_for(name: str, project_id=None):
    """Find the metadata for a generated file (prompt, refs, task id...)."""
    with STATE_LOCK:
        for g in _state_for(project_id)["generated"]:
            if g.get("file") == name:
                return dict(g)
    # The in-memory list is empty after a restart, so fall back to the
    # metadata that was written to disk.
    saved = config.load_generated_meta(project_id).get(name)
    return dict(saved) if isinstance(saved, dict) else None


def _download_name(name: str, entry) -> str:
    """Build a friendly download filename that keeps the prompt visible."""
    stem = _safe_stem(name)
    prompt = (entry or {}).get("prompt") or ""
    # Use the first line of the prompt as the label; keep it short.
    label = prompt.strip().split("\n")[0][:40]
    label = re.sub(r"[^0-9A-Za-z_.\-一-鿿]+", "_", label).strip("_")
    if label and label != stem:
        return f"{label}_{stem}.png"
    return f"{stem}.png"


@app.get("/api/download/{name}")
def download_single(name: str, request: Request):
    """Download one generated image with a descriptive filename."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    safe = os.path.basename(name)
    path = os.path.join(config.project_generated_dir(project_id), safe)
    # The picture may be in the object storage rather than on the disk.
    found = storage_service.local_path(path, project_id)
    if not found:
        raise HTTPException(404, "图片不存在")
    path = found
    entry = _entry_for(safe, project_id)
    download_name = _download_name(safe, entry)
    # The name can be Chinese, and a header only holds latin-1.  The plain
    # name is an ASCII fallback, the real name goes into the RFC 5987
    # field, which the browser understands.
    ascii_name = re.sub(r"[^0-9A-Za-z_.-]+", "_", download_name)[:80] \
        or "image.png"
    return FileResponse(
        path,
        media_type="image/png",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_name}"; '
                f"filename*=UTF-8''{quote(download_name)}"
            ),
        },
    )


@app.post("/api/download/zip")
def download_zip(payload: dict, request: Request):
    """Bundle generated images into a single ZIP archive.

    Body: {"files": ["a.png", ...], "name": "optional-archive-name"}
    """
    project_id = payload.get("project_id") or _project_id_from(request)
    require_project_access(request, project_id)
    files = payload.get("files") or []
    if isinstance(files, str):
        files = [files]
    if not files:
        raise HTTPException(400, "没有选择要下载的图片")

    # De-duplicate while preserving order.
    seen = set()
    picked = []
    for f in files:
        safe = os.path.basename(str(f))
        if not safe.lower().endswith(".png"):
            continue
        if safe in seen:
            continue
        seen.add(safe)
        picked.append(safe)

    if not picked:
        raise HTTPException(400, "没有可下载的图片")

    buffer = io.BytesIO()
    used = {}
    manifest = []
    folder = config.project_generated_dir(project_id)
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for safe in picked:
            path = os.path.join(folder, safe)
            if not os.path.exists(path):
                continue
            entry = _entry_for(safe, project_id)
            name = _download_name(safe, entry)
            # Avoid collisions when two prompts sanitise to the same name.
            if name in used:
                used[name] += 1
                base, ext = os.path.splitext(name)
                name = f"{base}_{used[name]}{ext}"
            else:
                used[name] = 1
            zf.write(path, arcname=name)
            manifest.append((name, (entry or {}).get("prompt", ""),
                             (entry or {}).get("model", ""),
                             (entry or {}).get("size", "")))

        # A small index so the downloaded set is still traceable.
        if manifest:
            lines = ["filename\tmodel\tsize\tprompt"]
            for name, prompt, model, size in manifest:
                lines.append(f"{name}\t{model}\t{size}\t{prompt.replace(chr(9), ' ')}")
            zf.writestr("prompts.tsv", "\n".join(lines))

    # An empty archive would look like a successful download that contains
    # nothing — say so instead.
    if not manifest:
        raise HTTPException(404, "找不到要下载的图片（可能属于另一本绘本）")

    buffer.seek(0)
    archive = _safe_stem(payload.get("name") or "storyboard")
    # The name may be Chinese, and a header can only hold latin-1.  The
    # plain name is an ASCII fallback, the real name goes into the
    # RFC 5987 field, which the browser understands.
    ascii_archive = re.sub(r"[^0-9A-Za-z_-]+", "_",
                           str(payload.get("name") or "storyboard"))[:40] \
        or "storyboard"
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_archive}.zip"; '
                f"filename*=UTF-8''{quote(archive + '.zip')}"
            ),
        },
    )


# --------------------------------------------------------------------------
# 3. Storyboard script
# --------------------------------------------------------------------------


@app.post("/api/storyboard")
def api_storyboard(request: Request, payload: dict):
    require_admin(request)
    project_id = payload.get("project_id")
    pdf = current_pdf(project_id)
    if not pdf:
        raise HTTPException(400, "请先上传 PDF")

    extra = payload.get("prompt") or ""
    refs = payload.get("refs") or []
    model = payload.get("model") or ""

    # How much the model may write, and how much it should think first.
    # The reasoning models (Claude Opus and friends) spend a big part of
    # the budget on thinking, so the limit has to be generous.
    try:
        max_tokens = int(payload.get("max_tokens") or 0)
    except (TypeError, ValueError):
        max_tokens = 0
    if max_tokens <= 0:
        max_tokens = config.STORYBOARD_MAX_TOKENS
    thinking = (payload.get("thinking") or "").strip() or config.STORYBOARD_THINKING

    # Where the pictures come from: the original PDF pages, or the
    # picture the user stitched together in step 1.
    source = payload.get("source") or "pdf"
    stitch_path = None
    stitch_file = payload.get("stitch") or ""
    if source == "stitch":
        if not stitch_file:
            raise HTTPException(400, "请先在第一步拼接一张图片")
        base = os.path.basename(str(stitch_file))
        candidate = os.path.join(config.project_montages_dir(project_id), base)
        if not os.path.isfile(candidate):
            raise HTTPException(404, "拼接的图片不存在")
        stitch_path = candidate

    try:
        md = build_storyboard(pdf["path"], extra_prompt=extra, refs=refs,
                              model=model or None, project_id=project_id,
                              stitch_path=stitch_path,
                              max_tokens=max_tokens,
                              thinking=thinking)
    except Exception as exc:
        traceback.print_exc()
        return _err(exc)

    with STATE_LOCK:
        _state_for(project_id)["storyboard"] = md
    # Keep it across a browser refresh.
    session = config.load_session(project_id)
    session["storyboard"] = md
    session["sb_prompt"] = extra
    session["sb_refs"] = refs
    session["sb_source"] = source
    session["sb_stitch"] = stitch_file if source == "stitch" else ""
    session["sb_thinking"] = thinking
    session["sb_max_tokens"] = max_tokens
    if model:
        session["sb_model"] = model
    session = config.save_session(session, project_id)
    return {"storyboard": md, "rev": int(session.get("rev") or 0)}


# --------------------------------------------------------------------------
# 3a. Reference images for the storyboard script
# --------------------------------------------------------------------------

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


@app.post("/api/shotboard/upload")
async def upload_shotboard_images(request: Request,
                                  files: List[UploadFile] = File(...),
                                  project_id: str = Form("")):
    """Upload images to use as storyboard frames in section 5."""
    project_id = project_id or _project_id_from(request)
    require_admin(request)
    folder = config.project_generated_dir(project_id)
    saved = []
    for file in files or []:
        name = os.path.basename(file.filename or "")
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXT:
            raise HTTPException(400, f"不支持的图片格式：{name or '(空)'}")
        raw = await file.read()
        if not raw:
            continue
        safe = f"upload_{uuid.uuid4().hex[:8]}_{os.path.splitext(name)[0]}{ext}"
        with open(os.path.join(folder, safe), "wb") as fh:
            fh.write(raw)
        # The picture also goes to the object storage.
        try:
            storage_service.upload(os.path.join(folder, safe), project_id)
        except Exception:
            pass
        item = {"file": safe, "name": name,
                "url": f"/files/generated/{project_id}/{safe}"}
        saved.append(item)
        # Remember it, so it shows up in the list of generated pictures.
        config.record_generated({
            "file": safe, "prompt": "", "refs": [], "model": "",
            "size": "", "task_id": "",
        }, project_id)
    if not saved:
        raise HTTPException(400, "没有读到图片内容")
    return {"images": saved}


@app.post("/api/storyboard/refs")
async def upload_storyboard_refs(request: Request,
                                 files: List[UploadFile] = File(...),
                                 project_id: str = Form("")):
    """Upload reference images that are handed to the model with the PDF."""
    project_id = project_id or _project_id_from(request)
    require_admin(request)
    folder = config.project_script_refs_dir(project_id)
    saved = []
    for file in files or []:
        name = os.path.basename(file.filename or "")
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXT:
            raise HTTPException(400, f"不支持的图片格式：{name or '(空)'}")
        raw = await file.read()
        if not raw:
            continue
        safe = f"{uuid.uuid4().hex[:8]}_{os.path.splitext(name)[0]}{ext}"
        with open(os.path.join(folder, safe), "wb") as fh:
            fh.write(raw)
        # The picture also goes to the object storage.
        try:
            storage_service.upload(os.path.join(folder, safe), project_id)
        except Exception:
            pass
        saved.append({"file": safe, "name": name,
                      "url": f"/files/script_refs/{project_id}/{safe}"})
    if not saved:
        raise HTTPException(400, "没有读到图片内容")
    return {"refs": saved}


@app.post("/api/storyboard/refs/delete")
def delete_storyboard_refs(payload: dict, request: Request):
    """Remove a stored reference image."""
    project_id = _project_id_from(request)
    require_admin(request)
    name = os.path.basename(payload.get("file") or "")
    if not name:
        raise HTTPException(400, "缺少文件名")
    path = os.path.join(config.project_script_refs_dir(project_id), name)
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass
    # Also remove it from the object storage.
    try:
        storage_service.remove(path, project_id)
    except Exception:
        pass
    return {"ok": True}


# --------------------------------------------------------------------------
# 6. Video generation (Seedance 2.0)
# --------------------------------------------------------------------------

@app.get("/api/videos/models")
def list_video_models(request: Request):
    """The video models the page offers.

    Every model comes with a "spec" that says what it can do — how long
    its videos may be, which resolutions and shapes it makes, and whether
    it understands the first/last frame.  The page uses the spec to adapt
    the controls to the model that is picked.
    """
    require_user(request)
    models = []
    for item in video_service.VIDEO_MODELS:
        spec = video_service.model_spec(item["id"])
        models.append({
            "id": item["id"],
            "label": item["label"],
            "spec": spec,
        })
    return {"models": models,
            "durations": video_service.VIDEO_DURATIONS,
            "duration_min": video_service.VIDEO_DURATION_MIN,
            "duration_max": video_service.VIDEO_DURATION_MAX,
            "duration_default": video_service.DEFAULT_VIDEO_DURATION,
            "sizes": video_service.VIDEO_SIZES,
            "resolutions": video_service.VIDEO_RESOLUTIONS,
            "ffmpeg": video_service.ffmpeg_available()}


@app.post("/api/videos/shot-prompts")
def video_shot_prompts(request: Request, payload: dict):
    """The prompt of every shot of the storyboard sheet, as Markdown.

    The page uses this to fill the "分镜提示词" of every video workspace,
    so each workspace gets the text of its own shot.
    """
    require_admin(request)
    session = config.load_session(payload.get("project_id"))
    cols = _shot_columns(session)
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        sheet = session.get("shotboard") or {}
        rows = normalize_rows(sheet.get("rows") or [], cols)
    else:
        rows = normalize_rows(rows, cols)

    shots = []
    for i, row in enumerate(rows, 1):
        shots.append({
            "no": str(row.get("no") or i),
            "index": i,
            "md": shotboard_service.shot_prompt_markdown(row, i),
            "refs": payload.get("refs_by_index", {}).get(str(i - 1), [])
                    if isinstance(payload.get("refs_by_index"), dict) else [],
        })
    return {"shots": shots,
            "markdown": shotboard_service.shot_prompts_markdown(rows)}


def _shot_columns(session, script=None):
    """The columns the book uses: the ones of its script.

    They are kept in the session, so the sheet still knows its columns
    when the script is not at hand.  A script without a table falls back
    to the standard columns.
    """
    session = session or {}
    saved = session.get("shot_columns")
    if isinstance(saved, list) and saved:
        out = []
        for c in saved:
            if isinstance(c, dict) and c.get("key") and c.get("label"):
                out.append((c["key"], c["label"]))
        if out:
            return out
    if script is None:
        script = session.get("storyboard") or ""
    return script_columns(script)


def _columns_json(cols):
    """The columns as the page wants them."""
    return [{"key": k, "label": l} for k, l in cols]


@app.get("/api/videos")
def list_videos(request: Request):
    """The videos of one book, newest first."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    folder = video_service.video_dir(project_id)
    items = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        if not name.lower().endswith((".mp4", ".webm", ".mov")):
            continue
        path = os.path.join(folder, name)
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            continue
        meta = video_service.load_video_meta(project_id).get(name, {})
        items.append({
            "file": name,
            "url": f"/files/videos/{project_id}/{name}" if project_id
                   else f"/files/videos/{name}",
            "prompt": meta.get("prompt", ""),
            "refs": meta.get("refs", []),
            "frame_refs": meta.get("frame_refs", []),
            "model": meta.get("model", video_service.VIDEO_MODEL),
            "duration": meta.get("duration", video_service.DEFAULT_VIDEO_DURATION),
            "size": meta.get("size", "16:9"),
            "bytes": os.path.getsize(path),
            "_mtime": stamp,
        })
    items.sort(key=lambda i: i.get("_mtime", 0), reverse=True)
    for item in items:
        item.pop("_mtime", None)
    return {"videos": items}


@app.post("/api/videos/generate")
def api_generate_video(request: Request, payload: dict):
    """Make one video with the Seedance model.

    Nothing happens until this endpoint is called, so the work is only
    paid for when the user really asks for a video.

    The prompt may arrive as one text, or in its two parts: the general
    part (the same for every shot) and the shot part (the Markdown of
    this shot).  The two are joined here.

    A reference video ("参考视频") may be sent along: either the name of
    an uploaded file or the name of a video that this book already has
    (the one of the previous shot).  It is uploaded to the gateway and
    handed to the model as `video_urls`.

    A first frame and a last frame ("首帧" / "尾帧") may be sent along as
    well: the first frame is cut out of the previous video with ffmpeg,
    the last frame is uploaded by hand.  They are handed to the model as
    `image_with_roles`.  The model does not accept them together with
    the reference images or the reference videos, so they win over both.
    """
    require_admin(request)
    prompt = (payload.get("prompt") or "").strip()
    general = (payload.get("general") or "").strip()
    shot_md = (payload.get("shot_md") or "").strip()
    if general or shot_md:
        prompt = shotboard_service.build_video_prompt(general, shot_md)
    if not prompt:
        raise HTTPException(400, "提示词不能为空")

    refs = payload.get("refs") or []
    if isinstance(refs, str):
        refs = [refs]
    video_refs = payload.get("video_refs") or []
    if isinstance(video_refs, (str, dict)):
        video_refs = [video_refs]
    video_refs = video_service.normalize_video_refs(video_refs)
    frame_refs = payload.get("frame_refs") or []
    if isinstance(frame_refs, (str, dict)):
        frame_refs = [frame_refs]
    frame_refs = video_service.normalize_frame_refs(frame_refs)
    project_id = payload.get("project_id") or ""
    model = payload.get("model") or None
    # Only the roles this model understands are kept — a model that
    # takes no first/last frame gets none, and one that takes only a
    # first frame gets only that.
    roles = video_service.model_frame_roles(model)
    frame_refs = [f for f in frame_refs if f["role"] in roles]
    # What the model accepts — the length, the shape and the resolution
    # differ from model to model.
    spec = video_service.model_spec(model)
    duration = video_service.clamp_duration(
        payload.get("duration"), spec["duration_default"],
        spec["duration_min"], spec["duration_max"])
    size = payload.get("size") or spec["sizes"][0]
    if size not in spec["sizes"]:
        size = spec["sizes"][0]
    resolution = payload.get("resolution") or spec["resolution_default"]
    if resolution not in spec["resolutions"]:
        resolution = spec["resolution_default"]
    generate_audio = payload.get("generate_audio")
    if generate_audio is None:
        generate_audio = True
    # With a dry run only the payload is built — the gateway is not
    # called, so nothing is paid for.  Used to check a request.
    dry_run = bool(payload.get("dry_run"))

    try:
        item = video_service.generate_video(
            prompt, refs=refs, model=model, duration=duration, size=size,
            project_id=project_id, resolution=resolution,
            generate_audio=bool(generate_audio),
            video_refs=video_refs, frame_refs=frame_refs, dry_run=dry_run,
            out_dir=video_service.video_dir(project_id))
    except Exception as exc:
        traceback.print_exc()
        return _err(exc)

    if dry_run:
        return {"results": [], "dry_run": True, "payload": item.get("payload", {})}

    if project_id:
        item["url"] = f"/files/videos/{project_id}/{item['file']}"
    video_service.record_video(item, project_id)
    return {"results": [item]}


@app.post("/api/videos/first-frame")
def video_first_frame(request: Request, payload: dict):
    """Cut the last frame out of a video, to be used as the first frame.

    The picture is used as the first frame ("首帧") of the next video,
    so the shots run into one another without a jump.  The result is a
    picture in the folder of the book; the browser shows it right away.

    `source` is the name of the video to take the frame from — normally
    the video of the previous shot.  Without it, the newest video of
    the book is used.
    """
    require_admin(request)
    project_id = payload.get("project_id") or _project_id_from(request)
    item = video_service.first_frame_from_previous_video(
        project_id, payload.get("exclude"), payload.get("source"))
    if not item:
        if not video_service.ffmpeg_available():
            raise HTTPException(
                400, "找不到 ffmpeg，无法截取视频帧（可在 .env 里设置 FFMPEG_BIN）")
        raise HTTPException(400, "还没有可以截取的视频，请先生成一段视频")
    # The picture also goes to the object storage, so it is there after
    # a restart of the server.
    try:
        storage_service.upload(
            os.path.join(config.project_video_frames_dir(project_id),
                         item["file"]), project_id)
    except Exception:
        pass
    return {"file": item["file"], "name": item["name"], "url": item["url"],
            "source": item.get("source", "")}


@app.post("/api/videos/upload-frame")
async def upload_video_frame(request: Request, file: UploadFile = File(...),
                              project_id: str = Form(""),
                              role: str = Form("last_frame")):
    """Upload the last frame ("尾帧") of a video.

    The picture is kept in the folder of this book, so it may also be
    used by another workspace of the same book.
    """
    require_admin(request)
    project_id = project_id or _project_id_from(request)
    if role not in video_service.VIDEO_FRAME_ROLES:
        role = "last_frame"
    name = os.path.basename(file.filename or "")
    ext = os.path.splitext(name)[1].lower()
    if ext not in video_service.VIDEO_FRAME_EXT:
        raise HTTPException(
            400, f"不支持的图片格式：{name or '(空)'}（只支持 PNG / JPG / WEBP）")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "没有读到图片内容")
    if len(raw) > video_service.VIDEO_FRAME_MAX_BYTES:
        raise HTTPException(400, "图片太大（上限 20MB）")

    safe = (f"{role}_{uuid.uuid4().hex[:8]}"
            f"{os.path.splitext(name)[0]}{ext}")
    folder = config.project_video_frames_dir(project_id)
    path = os.path.join(folder, safe)
    with open(path, "wb") as fh:
        fh.write(raw)
    try:
        storage_service.upload(path, project_id)
    except Exception:
        pass
    return {"file": safe, "name": name, "role": role, "bytes": len(raw),
            "url": (f"/files/video_frames/{project_id}/{safe}" if project_id
                    else f"/files/video_frames/{safe}")}


@app.get("/files/video_frames/{name:path}")
def serve_video_frame(request: Request, name: str):
    """Serve a first/last frame picture of a book."""
    return _serve_book_file(request, config.VIDEO_FRAMES_DIR, name, "图片")


@app.post("/api/videos/upload-ref")
async def upload_video_ref(request: Request, file: UploadFile = File(...),
                           project_id: str = Form("")):
    """Upload a video that is handed to the model as a reference.

    The file is kept in the folder of this book, so it may also be used
    by another workspace of the same book.
    """
    require_admin(request)
    project_id = project_id or _project_id_from(request)
    name = os.path.basename(file.filename or "")
    ext = os.path.splitext(name)[1].lower()
    if ext not in video_service.VIDEO_REF_EXT:
        raise HTTPException(
            400, f"不支持的视频格式：{name or '(空)'}（只支持 MP4 / MOV / WebM）")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "没有读到视频内容")
    if len(raw) > video_service.VIDEO_REF_MAX_BYTES:
        raise HTTPException(400, "视频太大（上限 50MB）")

    safe = f"{uuid.uuid4().hex[:8]}_{os.path.splitext(name)[0]}{ext}"
    folder = config.project_video_refs_dir(project_id)
    path = os.path.join(folder, safe)
    with open(path, "wb") as fh:
        fh.write(raw)
    # The file also goes to the object storage, so the disk does not
    # fill up with the uploaded videos.
    try:
        storage_service.upload(path, project_id)
    except Exception:
        pass
    return {"file": safe, "name": name, "bytes": len(raw),
            "url": f"/files/video_refs/{project_id}/{safe}" if project_id
                   else f"/files/video_refs/{safe}"}


@app.get("/files/video_refs/{name:path}")
def serve_video_ref(request: Request, name: str):
    """Serve an uploaded reference video of a book."""
    return _serve_book_file(request, config.VIDEO_REFS_DIR, name, "视频")


@app.post("/api/videos/delete")
def delete_video(payload: dict, request: Request):
    """Remove a video from the disk."""
    project_id = _project_id_from(request)
    require_admin(request)
    name = os.path.basename(payload.get("file") or "")
    if not name:
        raise HTTPException(400, "缺少文件名")
    path = os.path.join(video_service.video_dir(project_id), name)
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass
    # Also remove it from the object storage.
    try:
        storage_service.remove(path, project_id)
    except Exception:
        pass
    video_service.forget_video(name, project_id)
    return {"ok": True}


@app.get("/api/videos/download")
def download_video(request: Request, file: str = ""):
    """Send a video to the browser as a file."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    name = os.path.basename(file or "")
    if not name:
        raise HTTPException(400, "缺少文件名")
    path = os.path.join(video_service.video_dir(project_id), name)
    # With the CDN the video is fetched from the edge.
    key = storage_service.cos_key(path, project_id)
    if storage_service.cdn_enabled() and storage_service.in_cos(key):
        signed = storage_service.cdn_url(key)
        if signed:
            return RedirectResponse(url=signed, status_code=302)
    # The video may be in the object storage rather than on the disk.
    found = storage_service.local_path(path, project_id)
    if not found:
        raise HTTPException(404, "视频不存在")
    return FileResponse(found, media_type="video/mp4",
                        filename=name)


@app.get("/api/videos/download-all")
def download_all_videos(request: Request):
    """Every video of one book, packed into one ZIP."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    folder = video_service.video_dir(project_id)
    # The videos may be in the object storage rather than on the disk, so
    # the folder is listed in both places.
    names = storage_service.list_folder(
        folder, project_id,
        suffixes=(".mp4", ".webm", ".mov"),
    )
    if not names:
        raise HTTPException(400, "还没有视频")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            path = os.path.join(folder, name)
            found = storage_service.local_path(path, project_id)
            if found:
                zf.write(found, arcname=name)
    out = buffer.getvalue()

    project = project_service.get_project(project_id) or {}
    title = project.get("name") or "视频"
    stem = re.sub(r"[^0-9A-Za-z一-鿿_-]+", "_", title)[:40] or "videos"
    ascii_stem = re.sub(r"[^0-9A-Za-z_-]+", "_", title)[:40] or "videos"
    encoded = quote(f"{stem}_视频.zip")
    return Response(
        content=out,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_stem}_videos.zip"; '
                f"filename*=UTF-8''{encoded}"
            ),
        },
    )


@app.post("/api/videos/download-zip")
def download_videos_zip(payload: dict, request: Request):
    """The picked videos, packed into one ZIP."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    files = payload.get("files") or []
    if isinstance(files, str):
        files = [files]
    folder = video_service.video_dir(project_id)
    picked = []
    for f in files:
        name = os.path.basename(str(f))
        if name and os.path.isfile(os.path.join(folder, name)):
            picked.append(name)
    if not picked:
        raise HTTPException(400, "没有可下载的视频")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in picked:
            zf.write(os.path.join(folder, name), arcname=name)
    out = buffer.getvalue()
    return Response(
        content=out,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                'attachment; filename="videos.zip"; filename*=UTF-8\'\'videos.zip'
            ),
        },
    )


def _script_target(payload):
    """Return (script, version_id) for the live script or a saved version."""
    project_id = payload.get("project_id")
    version_id = payload.get("version_id")
    if version_id:
        version = script_versions.get_version(version_id, project_id)
        if not version:
            raise HTTPException(404, "找不到这个版本")
        return version.get("script") or "", version_id
    script = payload.get("script")
    if script is None:
        script = config.load_session(project_id).get("storyboard", "")
    return script or "", None


def _script_store(script, version_id, project_id=None):
    """Persist the script back to the session or to the saved version.

    Returns (rows, rev).  The revision is handed back because writing
    the script bumps it, and the page has to learn the new number —
    otherwise it keeps sending the old one and its next save is refused
    as a conflict, which reloads the page and throws the edit away.
    """
    rows = parse_storyboard(script)
    rev = None
    if version_id:
        script_versions.update_script(version_id, script, shots=len(rows),
                                      project_id=project_id)
    else:
        session = config.load_session(project_id)
        session["storyboard"] = script
        # The script decides which columns the sheet has.
        session["shot_columns"] = _columns_json(script_columns(script))
        session = config.save_session(session, project_id)
        rev = int(session.get("rev") or 0)
        with STATE_LOCK:
            _state_for(project_id)["storyboard"] = script
    return rows, rev


@app.post("/api/storyboard/rows/delete")
def delete_storyboard_row(request: Request, payload: dict):
    """Remove one shot row from the current script (or a saved version).

    The row is located by its source line number, so the surrounding
    headings and notes stay untouched.
    """
    require_admin(request)
    line = payload.get("line")
    version_id = payload.get("version_id")

    script, version_id = _script_target(payload)
    if line is None:
        raise HTTPException(400, "缺少行号")

    new_script, removed = delete_shot_rows(script, [line])
    if not removed:
        raise HTTPException(400, "这一行已经不在脚本里了")

    rows, rev = _script_store(new_script, version_id, payload.get("project_id"))
    return {"script": new_script, "removed": removed,
            "shots": len(rows), "rows": rows, "rev": rev}


@app.post("/api/shotboard/sync-script")
def sync_shotboard_to_script(request: Request, payload: dict):
    """Write the storyboard sheet back into the script.

    An edit made in section 5 (对白台词, 画面, …) is written into the
    Markdown script as well, so it really takes effect everywhere: in the
    script panel, in the saved versions, and after "按分镜脚本排版".
    """
    require_admin(request)
    rows = payload.get("rows") or []
    if not rows:
        raise HTTPException(400, "没有可写回的行")

    client_schema = payload.get("schema")
    if client_schema != SESSION_SCHEMA:
        return JSONResponse(
            {"error": "页面版本太旧，请在浏览器里按 Ctrl+Shift+R 强制刷新，"
                      "否则旧页面会把新数据覆盖掉。"},
            status_code=409,
        )

    version_id = payload.get("version_id")
    script, version_id = _script_target(payload)
    # The columns of the script decide the columns of the sheet.
    cols = script_columns(script)
    clean = normalize_rows(rows, cols)
    new_script = replace_shot_table(script, clean, cols)
    if new_script == script:
        return {"script": script, "changed": False}

    parsed, rev = _script_store(new_script, version_id, payload.get("project_id"))
    return {"script": new_script, "changed": True,
            "shots": len(parsed), "rows": parsed, "rev": rev}


@app.post("/api/storyboard/rows/add")
def add_storyboard_row(request: Request, payload: dict):
    """Append an empty shot row to the script, ready to be filled in."""
    require_admin(request)
    script, version_id = _script_target(payload)
    new_script, line = add_blank_shot_row(script)
    rows, rev = _script_store(new_script, version_id, payload.get("project_id"))
    return {"script": new_script, "line": line,
            "shots": len(rows), "rows": rows, "rev": rev}


@app.post("/api/storyboard/rows/update")
def update_storyboard_row(request: Request, payload: dict):
    """Change one cell of one shot row in the script."""
    require_admin(request)
    line = payload.get("line")
    key = payload.get("key")
    value = payload.get("value")
    if line is None or not key:
        raise HTTPException(400, "缺少行号或字段名")

    script, version_id = _script_target(payload)
    new_script, changed = update_shot_cell(script, line, key, value)
    if not changed:
        raise HTTPException(400, "这一格改不了")

    rows, rev = _script_store(new_script, version_id, payload.get("project_id"))
    return {"script": new_script, "shots": len(rows), "rows": rows, "rev": rev}


# --------------------------------------------------------------------------
# 3b. Saved versions of the storyboard script
# --------------------------------------------------------------------------


@app.get("/api/storyboard/versions")
def get_script_versions(request: Request):
    """List the saved script versions of this book."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    return {
        "versions": script_versions.list_versions(project_id),
        "confirmed": (script_versions.confirmed_version(project_id) or {}).get("id"),
    }


@app.post("/api/storyboard/versions")
def post_script_version(request: Request, payload: dict):
    """Save the current script as a version (or update an existing one)."""
    require_admin(request)
    project_id = payload.get("project_id")
    script = payload.get("script")
    if script is None:
        script = config.load_session(project_id).get("storyboard", "")
    name = (payload.get("name") or "").strip()
    shots = int(payload.get("shots") or 0)
    version = script_versions.save_version(
        script, name=name, shots=shots, version_id=payload.get("id"),
        project_id=project_id)
    return {"version": version}


@app.get("/api/storyboard/versions/{version_id}")
def get_script_version(version_id: str, request: Request):
    """Return one saved version, including its script text."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    version = script_versions.get_version(version_id, project_id)
    if not version:
        raise HTTPException(404, "找不到这个版本")
    return {"version": version}


@app.post("/api/storyboard/versions/{version_id}/rename")
def rename_script_version(request: Request, version_id: str, payload: dict):
    require_admin(request)
    project_id = payload.get("project_id")
    version = script_versions.rename_version(version_id,
                                             (payload.get("name") or "").strip(),
                                             project_id=project_id)
    if not version:
        raise HTTPException(404, "找不到这个版本")
    return {"version": version}


@app.post("/api/storyboard/versions/{version_id}/confirm")
def confirm_script_version(request: Request, version_id: str,
                           payload: dict = None):
    """Use this version for the storyboard sheet from now on."""
    require_admin(request)
    payload = payload or {}
    project_id = payload.get("project_id")
    version = script_versions.confirm_version(version_id, project_id=project_id)
    if not version:
        raise HTTPException(404, "找不到这个版本")
    script = version.get("script") or ""
    # The confirmed text becomes the current script.
    session = config.load_session(project_id)
    session["storyboard"] = script
    session = config.save_session(session, project_id)
    with STATE_LOCK:
        _state_for(project_id)["storyboard"] = script
    cols = script_columns(script)
    session["shot_columns"] = _columns_json(cols)
    session = config.save_session(session, project_id)
    rows = parse_storyboard(script, cols)
    return {"version": version, "script": script, "shots": len(rows),
            "rows": rows, "fields": _columns_json(cols),
            "rev": int(session.get("rev") or 0)}


@app.post("/api/storyboard/versions/{version_id}/delete")
def delete_script_version(version_id: str, request: Request):
    project_id = _project_id_from(request)
    require_admin(request)
    script_versions.delete_version(version_id, project_id=project_id)
    return {"ok": True, "versions": script_versions.list_versions(project_id)}


@app.get("/api/storyboard")
def get_storyboard(request: Request):
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    with STATE_LOCK:
        md = _state_for(project_id)["storyboard"]
    if not md:
        # Fall back to the persisted copy (e.g. after a server restart).
        md = config.load_session(project_id).get("storyboard", "")
        if md:
            with STATE_LOCK:
                _state_for(project_id)["storyboard"] = md
    return {"storyboard": md}


# --------------------------------------------------------------------------
# Session (workspaces / storyboard sheet survive a page refresh)
# --------------------------------------------------------------------------


def _project_id_from(request, payload=None):
    """Which book the request is about.

    The id can travel in the JSON body, in the query string or in a header.
    Multipart uploads carry it as a form field, which the upload endpoints
    read explicitly (see the `project_id: str = Form(...)` parameters) —
    without that, every picture would land in the shared folder instead of
    the folder of the book.
    """
    if payload and payload.get("project_id"):
        return payload["project_id"]
    pid = request.query_params.get("project")
    if pid:
        return pid
    header = request.headers.get("x-project-id")
    return header or None


@app.get("/api/session")
def get_session(request: Request):
    """Return the persisted project session."""
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    session = config.load_session(project_id)
    # Make sure the PDF pointer is valid (it may be missing after a restart).
    pdf = current_pdf(project_id)
    if pdf:
        session["pdf"] = pdf
    # The revision is bumped on every write, so a page that was left open
    # can tell that somebody else changed the book in the meantime.
    session["rev"] = int(session.get("rev") or 0)
    return session


@app.put("/api/session")
def put_session(request: Request, payload: dict):
    """Persist the project session.

    The client sends the parts it wants to keep; unknown keys are ignored so
    an older client can never corrupt the store.

    A client that runs an older build of the front end is rejected: its
    state is missing whatever the new build added, so letting it save would
    wipe those changes (a stale browser tab could undo a fresh one).

    A client that loaded the book before somebody else changed it is
    rejected too: the revision it sends is behind the stored one.
    """
    allowed = ("workspaces", "ws_seq", "storyboard", "sb_prompt", "sb_refs",
               "sb_model", "shotboard", "pdf", "pages", "shot_view",
               "shot_cols", "shot_fields", "shot_fields_schema",
               "shot_columns",
               "pdf_cols", "pdf_rows", "png_dpi",
               "video_model", "video_duration", "video_size", "video_general",
               "video_resolution", "video_extra_refs",
               "frames_pages", "frames_extra_refs", "stitches",
               "sb_source", "sb_stitch",
               # Which workspace tab is open in each panel.
               "active_ws", "sb_thinking", "sb_max_tokens")
    project_id = _project_id_from(request, payload)
    if not project_id:
        raise HTTPException(400, "缺少绘本项目编号")
    if not project_service.get_project(project_id):
        raise HTTPException(404, "找不到这本绘本")
    require_admin(request)
    session = config.load_session(project_id)

    client_schema = payload.get("shot_fields_schema")
    if client_schema != SESSION_SCHEMA:
        return JSONResponse(
            {"error": "页面版本太旧，请在浏览器里按 Ctrl+Shift+R 强制刷新，"
                      "否则旧页面会把新数据覆盖掉。"},
            status_code=409,
        )

    # Optimistic locking: the page sends the revision it loaded.
    stored_rev = int(session.get("rev") or 0)
    client_rev = payload.get("rev")
    if client_rev is not None and int(client_rev) < stored_rev:
        return JSONResponse(
            {"error": "这本绘本在别处被改过了，请刷新页面后再继续编辑。"},
            status_code=409,
        )

    for key in allowed:
        if key in payload:
            session[key] = payload[key]
    # save_session bumps the revision on every write.
    session = config.save_session(session, project_id)

    # Mirror the storyboard script into the in-memory state.
    if "storyboard" in payload:
        with STATE_LOCK:
            _state_for(project_id)["storyboard"] = payload["storyboard"] or ""

    # The shared pages show the fields the book shows, so when the
    # fields change, the pages are written again.
    if "shot_fields" in payload or "shot_columns" in payload:
        try:
            share_service.refresh_pages(project_id)
        except Exception:
            # A page that cannot be written does not stop the save.
            pass
    return {"ok": True, "rev": int(session.get("rev") or 0)}


# --------------------------------------------------------------------------
# 5. Storyboard sheet (images + script rows side by side)
# --------------------------------------------------------------------------


@app.put("/api/shotboard")
def put_shotboard(request: Request, payload: dict):
    """Persist the assembled storyboard sheet (image order + script rows)."""
    require_admin(request)
    project_id = payload.get("project_id")
    session = config.load_session(project_id)
    cols = _shot_columns(session)
    sheet = {
        "images": payload.get("images") or [],
        "rows": normalize_rows(payload.get("rows") or [], cols),
        "updated": payload.get("updated") or "",
    }
    session["shotboard"] = sheet
    session = config.save_session(session, project_id)
    return {"ok": True, "shotboard": sheet,
            "rev": int(session.get("rev") or 0)}


@app.get("/api/shotboard")
def get_shotboard(request: Request):
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    session = config.load_session(project_id)
    sheet = session.get("shotboard")
    cols = _shot_columns(session)
    if sheet and isinstance(sheet, dict):
        # Normalise on the way out so the client always sees the current
        # column set, even when the sheet was saved by an older version.
        sheet = dict(sheet)
        sheet["rows"] = normalize_rows(sheet.get("rows") or [], cols)
    return {"shotboard": sheet, "fields": _columns_json(cols)}


@app.post("/api/shotboard/pdf")
def post_shotboard_pdf(request: Request, payload: dict):
    """Build the PDF from the sheet the page currently shows.

    The rows come with the request, so the file holds exactly what is on
    screen — even when the last edit has not been written to the disk
    yet.  The images are taken from the saved sheet, because they are
    file names and not text.
    """
    require_admin(request)
    project_id = payload.get("project_id")
    if not project_id:
        raise HTTPException(400, "缺少绘本项目编号")
    session = config.load_session(project_id)
    sheet = session.get("shotboard") or {}
    if not isinstance(sheet, dict):
        sheet = {}
    fields = _shot_columns(session)

    rows_data = normalize_rows(payload.get("shots") or [], fields)
    if not rows_data:
        raise HTTPException(400, "分镜表还没有内容")
    images = payload.get("images")
    if not isinstance(images, list):
        images = sheet.get("images") or []

    visible = _visible_fields(payload.get("fields"), session, fields)
    cols = max(1, min(int(payload.get("cols") or 1), 6))
    rows_on_page = max(1, min(int(payload.get("rows_per_page") or 1), 4))

    project = project_service.get_project(project_id) or {}
    title = project.get("name") or "分镜表"

    data = _build_pdf_bytes(rows_data, images, project_id, title, visible,
                             cols, rows_on_page, fields)
    return _pdf_response(data, title)


def _visible_fields(fields, session, columns=None):
    """The keys of the fields that go into the file."""
    if columns is None:
        columns = list(shotboard_fields)
    known = {k for k, _ in columns}
    if isinstance(fields, list) and fields:
        return [f for f in fields if f in known]
    saved = session.get("shot_fields")
    if isinstance(saved, list) and saved:
        return [f for f in saved if f in known]
    return None


@app.post("/api/shotboard/png")
def post_shotboard_png(request: Request, payload: dict):
    """The storyboard sheet as PNG pictures.

    The sheet is laid out exactly like the PDF, and every page is then
    rendered into a PNG picture.  The pictures come back in one ZIP, so
    the whole sheet can be dropped into another program.

    `dpi` sets how big the pictures are.  150 is good for reading,
    300 is for printing.
    """
    require_admin(request)
    project_id = payload.get("project_id")
    if not project_id:
        raise HTTPException(400, "缺少绘本项目编号")
    session = config.load_session(project_id)
    sheet = session.get("shotboard") or {}
    if not isinstance(sheet, dict):
        sheet = {}
    fields = _shot_columns(session)

    rows_data = normalize_rows(payload.get("shots") or [], fields)
    if not rows_data:
        raise HTTPException(400, "分镜表还没有内容")
    images = payload.get("images")
    if not isinstance(images, list):
        images = sheet.get("images") or []

    visible = _visible_fields(payload.get("fields"), session, fields)
    cols = max(1, min(int(payload.get("cols") or 1), 6))
    rows_on_page = max(1, min(int(payload.get("rows_per_page") or 1), 4))
    dpi = max(72, min(int(payload.get("dpi") or 150), 400))

    project = project_service.get_project(project_id) or {}
    title = project.get("name") or "分镜表"

    data = _build_pdf_bytes(rows_data, images, project_id, title, visible,
                             cols, rows_on_page, fields)
    try:
        pages = pdf_export.render_png_pages(data, dpi=dpi)
    except Exception as exc:
        raise HTTPException(500, f"生成 PNG 失败: {exc}") from None

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in pages:
            zf.writestr(name, blob)
    out = buffer.getvalue()

    stem = re.sub(r"[^0-9A-Za-z一-鿿_-]+", "_", title)[:40] or "shotboard"
    ascii_stem = re.sub(r"[^0-9A-Za-z_-]+", "_", title)[:40] or "shotboard"
    encoded = quote(f"{stem}_PNG.zip")
    return Response(
        content=out,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_stem}_PNG.zip"; '
                f"filename*=UTF-8''{encoded}"
            ),
        },
    )


def _build_pdf_bytes(rows_data, images, project_id, title, visible,
                     cols, rows_on_page, columns=None):
    """Draw the sheet and return the PDF as bytes."""
    if columns is None:
        columns = list(shotboard_fields)
    try:
        return pdf_export.build_pdf(rows_data, images, columns,
                                    project_id=project_id, title=title,
                                    visible=visible, cols=cols,
                                    per_page=cols * rows_on_page)
    except Exception as exc:
        raise HTTPException(500, f"生成 PDF 失败: {exc}") from None


def _pdf_response(data, title):
    """The PDF as a file the browser downloads."""
    stem = re.sub(r"[^0-9A-Za-z一-鿿_-]+", "_", title)[:40] or "storyboard"
    # The title is Chinese, and a header can only hold latin-1.  So the
    # plain name is an ASCII fallback and the real name goes into the
    # RFC 5987 field, which the browser understands.
    ascii_stem = re.sub(r"[^0-9A-Za-z_-]+", "_", title)[:40] or "storyboard"
    encoded = quote(f"{stem}.pdf")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_stem}.pdf"; '
                f"filename*=UTF-8''{encoded}"
            ),
        },
    )


@app.get("/api/shotboard/pdf")
def get_shotboard_pdf(request: Request, fields: str = "", cols: int = 1,
                      rows: int = 1):
    """Download the storyboard sheet as a PDF file.

    One shot on every page (the picture next to the script), unless the
    page asks for a different layout.  Only the fields the user has
    switched on in the grid view are put into the file.
    """
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    session = config.load_session(project_id)
    sheet = session.get("shotboard") or {}
    if not isinstance(sheet, dict):
        sheet = {}
    columns = _shot_columns(session)
    rows_data = normalize_rows(sheet.get("rows") or [], columns)
    images = sheet.get("images") or []
    if not rows_data:
        raise HTTPException(400, "分镜表还没有内容")

    visible = None
    known = {k for k, _ in columns}
    if fields.strip():
        wanted = [f.strip() for f in fields.split(",") if f.strip()]
        visible = [f for f in wanted if f in known]
    else:
        saved = session.get("shot_fields")
        if isinstance(saved, list) and saved:
            visible = [f for f in saved if f in known]

    # How many shots sit next to each other, and how many rows of them
    # fit on one page.
    cols = max(1, min(int(cols or 1), 6))
    rows_on_page = max(1, min(int(rows or 1), 4))

    project = project_service.get_project(project_id) or {}
    title = project.get("name") or "分镜表"

    data = _build_pdf_bytes(rows_data, images, project_id, title, visible,
                             cols, rows_on_page, columns)
    return _pdf_response(data, title)


@app.post("/api/shotboard/parse")
def parse_shotboard(request: Request, payload: dict):
    """Parse a storyboard Markdown script into structured shot rows.

    The columns are the ones of the script itself, so a column the script
    made up ("人物/旁白音色", for example) is shown as well and is not
    thrown away.
    """
    require_user(request)
    md = payload.get("storyboard") or ""
    cols = script_columns(md)
    rows = parse_storyboard(md, cols)
    return {"rows": rows, "fields": [{"key": k, "label": l} for k, l in cols]}


# --------------------------------------------------------------------------
# 3b. Upload an existing storyboard script (skip the DeepSeek step)
# --------------------------------------------------------------------------


@app.post("/api/storyboard/upload")
async def upload_storyboard(request: Request, file: UploadFile = File(...)):
    """Accept a .md / .txt / .csv / .docx script and return it as Markdown."""
    require_admin(request)
    name = os.path.basename(file.filename or "")
    raw = await file.read()
    try:
        markdown, kind = import_script(name, raw)
    except ScriptImportError as exc:
        raise HTTPException(400, str(exc))
    if not markdown.strip():
        raise HTTPException(400, "文件里没有内容")
    # Show how many shots we could recognise, so the user knows at once
    # whether the file lines up with the storyboard columns.
    cols = script_columns(markdown)
    rows = parse_storyboard(markdown, cols)
    return {
        "storyboard": markdown,
        "format": kind,
        "filename": name,
        "shots": len(rows),
    }


# --------------------------------------------------------------------------
# 4b. Montage (stitch generated images into one canvas)
# --------------------------------------------------------------------------


@app.post("/api/montage")
def api_montage(payload: dict, request: Request):
    project_id = _project_id_from(request, payload)
    require_admin(request)
    files = payload.get("files") or []
    if not files:
        raise HTTPException(400, "请选择至少一张图片")
    try:
        item = montage(files, cols=payload.get("cols"),
                       labels=payload.get("labels"),
                       project_id=project_id,
                       out_dir=config.project_montages_dir(project_id))
    except Exception as exc:
        return _err(exc, 400)
    with STATE_LOCK:
        state = _state_for(project_id)
        state["montages"].append(item)
        current = list(state["montages"])
    return {"montage": item, "montages": current}


@app.get("/api/montages")
def list_montages(request: Request):
    project_id = _project_id_from(request)
    require_project_access(request, project_id)
    with STATE_LOCK:
        return {"montages": list(_state_for(project_id)["montages"])}


# --------------------------------------------------------------------------
# Accounts, projects and sharing
# --------------------------------------------------------------------------

COOKIE_NAME = "hb_token"


def _token_from_request(request):
    """The login token, from the header or the cookie."""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE_NAME) or ""


def current_user(request):
    """Return the logged-in account, or None."""
    payload = auth_service.read_token(_token_from_request(request))
    if not payload:
        return None
    return auth_service.get_user(payload.get("uid"))


def require_admin(request):
    """Raise 401/403 unless the caller is an admin."""
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    if user.get("role") != "admin":
        raise HTTPException(403, "这个操作需要管理员权限")
    return user


def require_user(request):
    """Raise 401 unless the caller is logged in."""
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


def require_project_access(request, project_id):
    """Raise 403 unless the caller may see this book.

    An admin may see every book.  A front-page account only sees the
    books that were shared with it.
    """
    user = require_user(request)
    if not project_id:
        # The shared folder (no book chosen) is for admins only.
        if user.get("role") != "admin":
            raise HTTPException(403, "这个操作需要管理员权限")
        return user
    if user.get("role") == "admin":
        return user
    if not project_service.can_view(user["id"], project_id):
        raise HTTPException(403, "这本绘本没有分享给你")
    return user


@app.post("/api/auth/login")
def api_login(payload: dict):
    """Log in with a user name and a password."""
    user, err = auth_service.login(payload.get("username"),
                                   payload.get("password"))
    if not user:
        raise HTTPException(401, err)
    token = auth_service.make_token(user["id"])
    response = JSONResponse({"user": user, "token": token})
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax",
                        max_age=auth_service.TOKEN_TTL)
    return response


@app.post("/api/auth/logout")
def api_logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE_NAME)
    return response


@app.get("/api/auth/me")
def api_me(request: Request, response: Response):
    """Who am I?  Returns {"user": null} when not logged in.

    The cookie is set again when the caller proved who it is with a
    header token instead: a picture is loaded by the browser with an
    `<img>` tag, and that tag can only carry the cookie, never the
    header.  So a browser whose cookie is gone (another host name was
    used before, or the cookie was cleared) would show every picture as
    broken even though it looks logged in.
    """
    user = current_user(request)
    if not user:
        return {"user": None}
    token = _token_from_request(request)
    if token and not request.cookies.get(COOKIE_NAME):
        response.set_cookie(COOKIE_NAME, token, httponly=True,
                            samesite="lax",
                            max_age=auth_service.TOKEN_TTL)
    return {"user": auth_service._public(user)}


@app.get("/api/auth/users")
def api_list_users(request: Request):
    """All accounts (admin only)."""
    require_admin(request)
    return {"users": auth_service.list_users(), "roles": auth_service.ROLES}


@app.post("/api/auth/users")
def api_create_user(request: Request, payload: dict):
    """Add an account (admin only)."""
    require_admin(request)
    user, err = auth_service.create_user(payload.get("username"),
                                         payload.get("password"),
                                         payload.get("role") or "client")
    if not user:
        raise HTTPException(400, err)
    return {"user": user}


@app.post("/api/auth/users/{user_id}/password")
def api_set_password(request: Request, user_id: str, payload: dict):
    """Change the password of an account (admin only)."""
    require_admin(request)
    ok, err = auth_service.set_password(user_id, payload.get("password"))
    if not ok:
        raise HTTPException(400, err)
    return {"ok": True}


@app.post("/api/auth/users/{user_id}/role")
def api_set_role(request: Request, user_id: str, payload: dict):
    """Change the permission of an account (admin only)."""
    require_admin(request)
    ok, err = auth_service.set_role(user_id, payload.get("role"))
    if not ok:
        raise HTTPException(400, err)
    return {"ok": True}


@app.delete("/api/auth/users/{user_id}")
def api_delete_user(request: Request, user_id: str):
    """Remove an account (admin only)."""
    require_admin(request)
    if not auth_service.delete_user(user_id):
        raise HTTPException(404, "找不到这个账号")
    return {"ok": True}


@app.get("/api/projects")
def api_list_projects(request: Request):
    """The list of books."""
    user = require_user(request)
    if user.get("role") == "admin":
        projects = project_service.list_projects()
    else:
        projects = project_service.projects_for_user(user["id"])
    return {"projects": projects,
            "current": _project_id_from(request)}


# --------------------------------------------------------------------------
# The shared storyboard pages
# --------------------------------------------------------------------------

@app.post("/api/share-pages")
def api_create_share_page(request: Request, payload: dict):
    """Build a shareable page with the storyboards of some books.

    The page is a single HTML file with the pictures inside it, so it can
    be sent to anybody.  A link to the page is given as well.
    """
    require_user(request)
    ids = payload.get("project_ids") or payload.get("projects") or []
    if isinstance(ids, str):
        ids = [ids]
    try:
        record = share_service.build_page(ids, payload.get("title"))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"page": _share_page_json(record)}


@app.get("/api/share-pages")
def api_list_share_pages(request: Request):
    """Every shareable page that was made."""
    require_user(request)
    return {"pages": [_share_page_json(p) for p in share_service.list_pages()]}


@app.delete("/api/share-pages/{page_id}")
def api_delete_share_page(request: Request, page_id: str):
    """Remove a shareable page."""
    require_user(request)
    if not share_service.delete_page(page_id):
        raise HTTPException(404, "找不到这个分享页")
    return {"ok": True}


@app.get("/api/share-pages/{page_id}/download")
def api_download_share_page(request: Request, page_id: str):
    """The HTML file of a shareable page, to save it and send it on.

    The file is a stand-alone one: the pictures are in it, and it never
    talks to the server.  Changes made in it are only kept on the
    computer of the person who opened it.
    """
    require_user(request)
    record = share_service.get_page(page_id)
    if not record:
        raise HTTPException(404, "找不到这个分享页")
    html_text = share_service.offline_page_html(page_id)
    if not html_text:
        raise HTTPException(404, "这个分享页的文件已经不在了")
    name = re.sub(r"[^\w一-鿿.-]+", "_",
                  record.get("title") or page_id)[:80] or page_id
    ascii_name = re.sub(r"[^0-9A-Za-z_.-]+", "_", name)[:80]
    # A Chinese-only name leaves nothing behind: use a plain name then.
    if not ascii_name.strip("._-"):
        ascii_name = "storyboard-share"
    return Response(
        content=html_text.encode("utf-8"),
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_name}.html"; '
                f"filename*=UTF-8''{quote(name)}.html"
            )
        },
    )


@app.get("/share/{page_id}")
def share_page(page_id: str):
    """A shared storyboard page.  No sign-in is needed to see it."""
    html_text = share_service.page_html(page_id)
    if not html_text:
        raise HTTPException(404, "这个分享页已经不在了")
    return Response(content=html_text.encode("utf-8"),
                    media_type="text/html; charset=utf-8")


@app.get("/share/{page_id}/pdf/{project_id}")
def share_page_pdf(page_id: str, project_id: str):
    """The PDF of one of the books on a shared page.

    No sign-in is needed: the page it belongs to is public too.
    """
    record = share_service.get_page(page_id)
    if not record:
        raise HTTPException(404, "这个分享页已经不在了")
    if project_id not in (record.get("projects") or []):
        raise HTTPException(404, "这个分享页里没有这本绘本")
    data = share_service.share_pdf(project_id)
    if not data:
        raise HTTPException(404, "这本绘本没有 PDF 原文件")
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": "inline"})


@app.post("/api/share-pages/{page_id}/edits")
def api_save_share_page_edits(page_id: str, payload: dict):
    """Save the changes that were made in a shared page.

    The page is written again with the changes in it, so whoever opens
    it later sees them.
    """
    edits = payload.get("edits") or {}
    if not isinstance(edits, dict):
        raise HTTPException(400, "改动的格式不对")
    try:
        share_service.save_edits(page_id, edits)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    record = share_service.rebuild_page(page_id)
    if not record:
        raise HTTPException(404, "这个分享页已经不在了")
    return {"ok": True, "page": _share_page_json(record)}


def _share_page_json(record):
    """A shareable page, in the shape the page wants it."""
    return {
        "id": record.get("id"),
        "title": record.get("title") or "",
        "projects": record.get("projects") or [],
        "created_at": record.get("created_at") or "",
        "bytes": record.get("bytes") or 0,
        "url": f"/share/{record.get('id')}",
        "download": f"/api/share-pages/{record.get('id')}/download",
    }


@app.post("/api/projects")
def api_create_project(request: Request, payload: dict):
    """Add a new book (admin only)."""
    require_admin(request)
    project = project_service.create_project(payload.get("name"))
    return {"project": project}


@app.post("/api/projects/{project_id}/rename")
def api_rename_project(request: Request, project_id: str, payload: dict):
    """Rename a book (admin only)."""
    require_admin(request)
    project = project_service.rename_project(project_id, payload.get("name"))
    if not project:
        raise HTTPException(404, "找不到这本绘本")
    return {"project": project}


@app.delete("/api/projects/{project_id}")
def api_delete_project(request: Request, project_id: str):
    """Remove a book (admin only)."""
    require_admin(request)
    if not project_service.delete_project(project_id):
        raise HTTPException(404, "找不到这本绘本")
    return {"ok": True}


@app.get("/api/projects/{project_id}/shares")
def api_list_shares(request: Request, project_id: str):
    """The accounts a book is shared with (admin only)."""
    require_admin(request)
    shares = project_service.list_shares(project_id)
    users = {u["id"]: u for u in auth_service.list_users()}
    out = []
    for s in shares:
        u = users.get(s.get("user_id"))
        if u:
            out.append({"user_id": u["id"], "username": u["username"],
                        "role": u.get("role", "client"),
                        "created_at": s.get("created_at", "")})
    return {"shares": out, "users": auth_service.list_users()}


@app.post("/api/projects/{project_id}/shares")
def api_share_project(request: Request, project_id: str, payload: dict):
    """Share a book with an account (admin only)."""
    require_admin(request)
    if not project_service.get_project(project_id):
        raise HTTPException(404, "找不到这本绘本")
    user_id = payload.get("user_id")
    if not auth_service.get_user(user_id):
        raise HTTPException(404, "找不到这个账号")
    share = project_service.share_project(project_id, user_id)
    return {"share": share}


@app.delete("/api/projects/{project_id}/shares/{user_id}")
def api_unshare_project(request: Request, project_id: str, user_id: str):
    """Stop sharing a book with an account (admin only)."""
    require_admin(request)
    project_service.unshare_project(project_id, user_id)
    return {"ok": True}


# --------------------------------------------------------------------------
# The conversation log of a book
# --------------------------------------------------------------------------

@app.get("/api/projects/{project_id}/conversations")
def api_list_conversations(request: Request, project_id: str):
    """The conversations of one book, newest first."""
    require_project_access(request, project_id)
    convs = conversation_service.list_conversations(project_id)
    # The list itself stays small; the messages are fetched on demand.
    summary = [{"id": c["id"], "title": c.get("title", ""),
                "created_at": c.get("created_at", ""),
                "updated_at": c.get("updated_at", ""),
                "count": len(c.get("messages", [])),
                "preview": _conversation_preview(c)} for c in convs]
    return {"conversations": summary}


def _conversation_preview(conv):
    """The first words of the last message, for the list in the sidebar."""
    msgs = conv.get("messages") or []
    if not msgs:
        return ""
    last = msgs[-1]
    text = (last.get("text") or "").strip().replace("\n", " ")
    if not text:
        text = f"[{last.get('kind', '消息')}]"
    return text[:40]


@app.get("/api/projects/{project_id}/conversations/{conversation_id}")
def api_get_conversation(request: Request, project_id: str, conversation_id: str):
    """One conversation with all its messages."""
    require_project_access(request, project_id)
    conv = conversation_service.get_conversation(project_id, conversation_id)
    if not conv:
        raise HTTPException(404, "找不到这条对话")
    return {"conversation": conv}


@app.post("/api/projects/{project_id}/conversations")
def api_create_conversation(request: Request, project_id: str, payload: dict):
    """Start a new conversation for one book."""
    require_project_access(request, project_id)
    conv = conversation_service.create_conversation(
        project_id, payload.get("title"), role=payload.get("role"))
    return {"conversation": conv}


@app.post("/api/projects/{project_id}/conversations/{conversation_id}/messages")
def api_append_message(request: Request, project_id: str, conversation_id: str,
                        payload: dict):
    """Add one entry to a conversation."""
    require_project_access(request, project_id)
    conv = conversation_service.append_message(
        project_id, conversation_id,
        payload.get("role", "user"), payload.get("text"),
        kind=payload.get("kind"), ref=payload.get("ref"))
    if not conv:
        raise HTTPException(400, "消息是空的")
    return {"conversation": conv}


@app.post("/api/projects/{project_id}/conversations/{conversation_id}/rename")
def api_rename_conversation(request: Request, project_id: str,
                             conversation_id: str, payload: dict):
    """Give a conversation another name."""
    require_project_access(request, project_id)
    conv = conversation_service.rename_conversation(
        project_id, conversation_id, payload.get("title"))
    if not conv:
        raise HTTPException(404, "找不到这条对话")
    return {"conversation": conv}


@app.post("/api/projects/{project_id}/conversations/{conversation_id}/clear")
def api_clear_conversation(request: Request, project_id: str,
                           conversation_id: str):
    """Throw the messages of a conversation away."""
    require_project_access(request, project_id)
    conv = conversation_service.clear_messages(project_id, conversation_id)
    if not conv:
        raise HTTPException(404, "找不到这条对话")
    return {"conversation": conv}


@app.delete("/api/projects/{project_id}/conversations/{conversation_id}")
def api_delete_conversation(request: Request, project_id: str,
                            conversation_id: str):
    """Remove a conversation."""
    require_project_access(request, project_id)
    if not conversation_service.delete_conversation(project_id, conversation_id):
        raise HTTPException(404, "找不到这条对话")
    return {"ok": True}


@app.get("/api/client/projects")
def api_client_projects(request: Request):
    """The books the logged-in account may look at (front page).

    An admin sees every book; a front-page account only sees the books
    that were shared with it.
    """
    user = require_user(request)
    if user.get("role") == "admin":
        projects = project_service.list_projects()
    else:
        projects = project_service.projects_for_user(user["id"])
    return {"projects": projects}


@app.get("/api/client/projects/{project_id}/sheet")
def api_client_sheet(request: Request, project_id: str):
    """The storyboard sheet of one shared book (front page)."""
    user = require_user(request)
    if user.get("role") != "admin" \
            and not project_service.can_view(user["id"], project_id):
        raise HTTPException(403, "这本绘本没有分享给你")
    project = project_service.get_project(project_id)
    if not project:
        raise HTTPException(404, "找不到这本绘本")
    session = project_service.load_session(project_id)
    cols = _shot_columns(session)
    shotboard = session.get("shotboard") or {"images": [], "rows": []}
    if isinstance(shotboard, dict):
        shotboard = dict(shotboard)
        shotboard["rows"] = normalize_rows(shotboard.get("rows") or [], cols)
    return {
        "project": project,
        "shotboard": shotboard,
        "shot_view": session.get("shot_view", "grid"),
        "shot_cols": session.get("shot_cols", 3),
        "shot_fields": session.get("shot_fields"),
        "fields": _columns_json(cols),
    }


@app.put("/api/client/projects/{project_id}/sheet")
def api_client_save_sheet(request: Request, project_id: str, payload: dict):
    """Save the storyboard sheet from the front page.

    Only the text of the existing shots is taken over: a client may edit
    what is written on a card, but it can never delete a shot or a picture.
    """
    user = require_user(request)
    if user.get("role") != "admin" \
            and not project_service.can_view(user["id"], project_id):
        raise HTTPException(403, "这本绘本没有分享给你")

    incoming = payload.get("shotboard") or {}
    session = project_service.load_session(project_id)
    sheet = session.get("shotboard") or {"images": [], "rows": []}
    sheet = {
        "images": sheet.get("images") or [],
        "rows": sheet.get("rows") or [],
        "updated": incoming.get("updated") or sheet.get("updated") or "",
    }

    # Merge the text of every shot the client sent back.
    in_rows = incoming.get("rows") or []
    for index, row in enumerate(in_rows):
        if index >= len(sheet["rows"]):
            break
        if not isinstance(row, dict):
            continue
        target = sheet["rows"][index]
        for key, value in row.items():
            if key in ("images", "no"):
                continue
            target[key] = value

    session["shotboard"] = sheet
    session = project_service.save_session(session, project_id)
    return {"ok": True, "shotboard": sheet, "rev": int(session.get("rev") or 0)}


# --------------------------------------------------------------------------
# Health / config
# --------------------------------------------------------------------------


@app.get("/api/config")
def api_config(request: Request):
    require_user(request)
    return {
        "image_model": config.IMAGE_MODEL,
        "vision_model": config.VISION_MODEL,
        "text_model": config.DEEPSEEK_MODEL,
        "storyboard_model": config.STORYBOARD_MODEL,
        "storyboard_models": config.STORYBOARD_MODELS,
        "storyboard_max_tokens": config.STORYBOARD_MAX_TOKENS,
        "storyboard_thinking": config.STORYBOARD_THINKING,
        "has_image_key": bool(config.APIMART_KEY),
        "has_text_key": bool(config.DEEPSEEK_KEY),
        "has_anthropic_key": bool(config.ANTHROPIC_KEY),
        "proxy": config.get_proxy(),
    }


@app.get("/api/storage")
def api_storage(request: Request):
    """Where the files are and how much space they take.

    It tells the admin whether the pictures go to the object storage or
    stay on the server disk, and how full that disk is.
    """
    require_admin(request)
    usage = storage_service.usage()
    return {
        "cos_enabled": storage_service.cos_enabled(),
        "cos_bucket": storage_service.cos_bucket(),
        "cos_region": storage_service.cos_region(),
        "cos_url": storage_service.cos_public_url(),
        "local_bytes": usage["bytes"],
        "local_files": usage["files"],
        "work_dir": config.WORK_DIR,
        "data_dir": config.DATA_DIR,
    }


@app.middleware("http")
async def no_cache_for_frontend(request, call_next):
    """Static assets are edited often; never let the browser serve a stale copy."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


@app.get("/")
def index():
    return FileResponse(os.path.join(config.STATIC_DIR, "index.html"))


@app.get("/client")
def client_page():
    """The front page: the nine-grid storyboard of the shared books."""
    return FileResponse(os.path.join(config.STATIC_DIR, "client.html"))


@app.get("/login")
def login_page():
    """The sign-in page."""
    return FileResponse(os.path.join(config.STATIC_DIR, "login.html"))


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
