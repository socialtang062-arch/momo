"""Build a standalone HTML page that shows the storyboard of some books.

The page is a single file: the pictures are put into it as base64, so it
can be sent by mail or chat and opened by a double click — no server and
no folder of pictures needed.

The page has a white background, and every field can be edited right in
it.  What is edited is written in red, so the changes are easy to see.
Saving puts the changes into the page again, so whoever opens the page
later sees them.

The pages are kept in the data folder, so a link to a page keeps working
for as long as the file is there.
"""

import base64
import html
import io
import json
import os
import re
import threading
import time
import uuid

from . import config, db, project_service, storage_service

_lock = threading.RLock()

# The namespace the shared pages live in.
NS_SHARE_PAGES = "share_pages"

# The namespace the changes people made in the pages live in.
NS_SHARE_EDITS = "share_edits"

# How wide a picture may be in the page.  A bigger picture is made
# smaller, so the file stays a size that can be sent by mail.
IMAGE_MAX_WIDTH = 1400

# A picture bigger than this (in bytes) is made smaller too.
IMAGE_MAX_BYTES = 400 * 1024

# How good the smaller pictures are.  80 is good enough to look at and
# keeps the file small.
IMAGE_QUALITY = 80

# The mime type of every picture format we can put into the page.
MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def new_id():
    return f"sp_{uuid.uuid4().hex[:12]}"


def pages_dir():
    """The folder the shared pages are written to."""
    folder = os.path.join(config.DATA_DIR, "share_pages")
    os.makedirs(folder, exist_ok=True)
    return folder


def page_path(page_id):
    return os.path.join(pages_dir(), f"{page_id}.html")


# --------------------------------------------------------------------------
# The data of a book that goes into the page
# --------------------------------------------------------------------------

def _book_columns(session, rows):
    """The columns of a book: the ones of its script.

    A column the script made up ("人物/旁白音色", for example) is kept
    under its own name, so nothing the script wrote is lost.
    """
    from .shotboard_service import script_columns

    cols = script_columns(session.get("storyboard") or "")
    if not cols:
        cols = list(_STANDARD_COLUMNS)
    have = {k for k, _ in cols}
    # A column that is in the rows but not in the script (an older book)
    # is added at the end, so its text is not lost either.
    for row in rows or []:
        for key in (row or {}):
            if key.startswith("_") or key in have:
                continue
            have.add(key)
            cols.append((key, _nice_label(key)))
    return cols


# The name a column gets when the script did not name it.
_NICE_LABELS = {
    "action": "角色微动作和运镜",
    "camera": "镜头运动",
    "shot_size": "景别",
    "core": "画面",
    "note": "备注",
    "page": "对应页数",
    "duration": "时长",
    "dialogue": "对白台词",
    "narration": "旁白（陈述语）",
    "audio": "音效与配音",
    "emotion": "人物情绪",
}


def _nice_label(key):
    """A readable name for a column the script did not name."""
    return _NICE_LABELS.get(key, key)


# The columns a book has when its script has no table.
_STANDARD_COLUMNS = [
    ("no", "编号"),
    ("duration", "时长"),
    ("action", "角色微动作和运镜"),
    ("dialogue", "对白台词"),
    ("core", "画面"),
    ("narration", "旁白（陈述语）"),
    ("audio", "音效与配音"),
    ("emotion", "人物情绪"),
    ("note", "备注"),
    ("page", "对应页数"),
]


def _read_image(project_id, name):
    """The bytes of a picture of a book, or None."""
    if not name:
        return None
    base = os.path.basename(str(name))
    if not base or base.startswith("."):
        return None
    folder = config.project_generated_dir(project_id)
    path = os.path.join(folder, base)
    # The picture may be in the object storage instead of on the disk.
    raw = storage_service.read_bytes(path, project_id)
    if raw is None:
        # An uploaded picture lives in another folder.
        for kind in ("uploads", "pages", "script_refs"):
            alt = os.path.join(config.project_dir(project_id, kind), base)
            raw = storage_service.read_bytes(alt, project_id)
            if raw is not None:
                return raw
        return None
    return raw


def _image_data_url(project_id, name):
    """A picture of a book as a "data:" URL, ready for an <img> tag."""
    raw = _read_image(project_id, name)
    if not raw:
        return None
    ext = os.path.splitext(str(name))[1].lower()
    mime = MIME_TYPES.get(ext, "image/png")
    # A big picture is made smaller, so the file stays small enough to
    # be sent around.
    try:
        raw, mime = _shrink(raw, ext)
    except Exception:
        pass
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _shrink(raw, ext):
    """Make a picture smaller, so the page stays a size that can be sent.

    A picture that is already small is left alone.  A bigger one is made
    narrower and turned into a JPEG, which is many times smaller than a
    PNG of the same picture.
    """
    try:
        from PIL import Image
    except ImportError:
        return raw, MIME_TYPES.get(ext, "image/png")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.width <= IMAGE_MAX_WIDTH and len(raw) <= IMAGE_MAX_BYTES:
                return raw, MIME_TYPES.get(ext, "image/png")
            height = round(im.height * IMAGE_MAX_WIDTH / im.width)
            im = im.convert("RGB")
            im = im.resize((IMAGE_MAX_WIDTH, height), Image.LANCZOS)
            out = io.BytesIO()
            im.save(out, "JPEG", quality=IMAGE_QUALITY, optimize=True)
            return out.getvalue(), "image/jpeg"
    except Exception:
        return raw, MIME_TYPES.get(ext, "image/png")


def _visible_fields(session, cols):
    """The columns that go into the shared page.

    Only the fields the user has switched on in the grid view are shared:
    a field that is hidden in the studio stays hidden in the page.
    """
    known = {k for k, _ in cols}
    visible = session.get("shot_fields")
    if isinstance(visible, list) and visible:
        kept = [k for k in visible if k in known]
        if kept:
            return [(k, l) for k, l in cols if k in kept]
    # Nothing was chosen: everything goes in.
    return list(cols)


def _pdf_bytes(project_id):
    """The PDF of a book as bytes, or None.

    The PDF may be in the object storage rather than on the disk, so it
    is fetched from there when it is missing.
    """
    session = project_service.load_session(project_id) or {}
    pdf = session.get("pdf") or {}
    path = pdf.get("path")
    if not path:
        return None
    found = storage_service.local_path(path, project_id)
    if not found:
        return None
    try:
        with open(found, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _pdf_data_url(project_id):
    """The PDF of a book as a "data:" URL, ready for an <embed> tag.

    The PDF is made much lighter first: the pages are drawn as small
    pictures, so the file stays a size that can be sent around.  The
    original PDF is kept on the server, so the link to it still works.
    """
    raw = _pdf_bytes(project_id)
    if not raw:
        return None
    slim = _slim_pdf(raw)
    if slim is None:
        slim = raw
    return "data:application/pdf;base64," + \
        base64.b64encode(slim).decode("ascii")


def _slim_pdf(raw):
    """A much smaller PDF with the same pages.

    Every page is drawn once as a small picture and put back into a new
    PDF.  The text is gone, but the pages can still be looked at, which
    is what the reader of the shared page wants.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return None
    try:
        src = fitz.open(stream=raw, filetype="pdf")
    except Exception:
        return None
    try:
        out = fitz.open()
        zoom = 1.2
        matrix = fitz.Matrix(zoom, zoom)
        for page in src:
            pix = page.get_pixmap(matrix=matrix)
            image = pix.tobytes("jpeg", jpg_quality=65)
            new_page = out.new_page(width=page.rect.width,
                                    height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=image)
        buffer = io.BytesIO()
        out.save(buffer, deflate=True, garbage=4)
        return buffer.getvalue()
    except Exception:
        return None
    finally:
        try:
            src.close()
        except Exception:
            pass


def book_data(project_id, edits=None, with_pdf=False):
    """Everything of one book that goes into a shared page.

    `edits` are the changes that were made in the page: they replace the
    text of the book.  `with_pdf` puts the PDF of the book into the
    data; it is only needed for the file that goes to the disk.
    """
    project = project_service.get_project(project_id) or {}
    session = project_service.load_session(project_id)
    sheet = session.get("shotboard") or {}
    rows = sheet.get("rows") or []
    images = sheet.get("images") or []
    cols = _book_columns(session, rows)
    edits = edits or {}

    shots = []
    n = max(len(rows), len(images))
    for i in range(n):
        row = dict(rows[i] if i < len(rows) else {})
        files = images[i] if i < len(images) else []
        if not isinstance(files, list):
            files = [files]
        pics = []
        for f in files:
            url = _image_data_url(project_id, f)
            if url:
                pics.append(url)
        shots.append({
            "no": str(row.get("no") or i + 1),
            "cells": {key: str(row.get(key, "") or "") for key, _ in cols},
            "pics": pics,
            # The text that was changed in the page, if any.
            "edited": edits.get(str(i), {}),
        })
    # The columns that go on a card.  The number is in the picture
    # itself, so it is not repeated as a label.
    fields = [(k, l) for k, l in _visible_fields(session, cols) if k != "no"]
    pdf = session.get("pdf") or {}
    return {
        "id": project_id,
        "name": project.get("name") or "绘本",
        "updated_at": project.get("updated_at") or "",
        "fields": fields,
        "shots": shots,
        # The PDF the book was made from, so it can be looked at.
        "pdf_name": pdf.get("name") or "",
        "pdf_url": _pdf_data_url(project_id) if with_pdf else "",
    }


# --------------------------------------------------------------------------
# The page itself
# --------------------------------------------------------------------------

def _esc(text):
    return html.escape(str(text if text is not None else ""), quote=True)


def _render_html(books, title, page_id="", offline=False):
    """The HTML of the page: the books with their storyboards.

    `offline` is for the file that is saved to the disk: there the
    changes are only kept on the computer, so the file never talks to
    the server.
    """
    parts = []
    parts.append(
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n"
        "<meta charset=\"UTF-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">\n"
        f"<title>{_esc(title)}</title>\n"
        "<style>\n" + _CSS + "</style>\n</head>\n<body>\n"
    )

    parts.append('<header class="top">\n  <div class="wrap">\n')
    parts.append(f'    <h1>{_esc(title)}</h1>\n')
    names = "、".join(b["name"] for b in books)
    parts.append(f'    <p class="sub">{_esc(names)} · {len(books)} 本绘本'
                 f' · 共 {sum(len(b["shots"]) for b in books)} 个镜头</p>\n')
    parts.append('  </div>\n</header>\n')

    # The page: the books on the right, the list of them on the left.
    parts.append('<div class="layout">\n')

    # The list of the books, on the left.
    if len(books) > 1:
        parts.append('<nav class="toc">\n  <div class="wrap">\n')
        parts.append('    <span class="toc-title">绘本目录</span>\n')
        for b in books:
            count = len(b["shots"])
            parts.append(
                f'    <a href="#book-{_esc(b["id"])}">'
                f'<span class="toc-name">{_esc(b["name"])}</span>'
                f'<span class="toc-count">{count} 镜</span></a>\n')
        parts.append("  </div>\n</nav>\n")

    parts.append('<main class="books">\n')
    for b in books:
        parts.append(f'<section class="book" id="book-{_esc(b["id"])}">\n')
        parts.append('<div class="wrap">\n')
        parts.append(f'  <h2>{_esc(b["name"])}')
        # The button that shows the PDF the book was made from.
        if b.get("pdf_name"):
            # The file on the disk carries the PDF with it, so it works
            # without a server.  The page on the server takes the PDF
            # from the server, so the page stays small.
            if offline:
                pdf_src = b.get("pdf_url") or ""
            else:
                pdf_src = f"/share/{_esc(page_id)}/pdf/{_esc(b['id'])}" \
                    if page_id else ""
            if pdf_src:
                parts.append(
                    f'    <button class="pdfbtn" type="button" '
                    f'data-pdf="{_esc(pdf_src)}" '
                    f'data-pdf-name="{_esc(b["pdf_name"])}">'
                    f'查看 PDF 原文件</button>\n')
        parts.append("</h2>\n")
        if b.get("updated_at"):
            parts.append(f'  <p class="meta">更新于 {_esc(b["updated_at"])}</p>\n')
        if not b["shots"]:
            parts.append('  <p class="empty">这本绘本还没有分镜表。</p>\n')
        else:
            parts.append('  <div class="grid">\n')
            for si, shot in enumerate(b["shots"]):
                parts.append(_render_card(shot, b["fields"], b["id"], si))
            parts.append("  </div>\n")
        parts.append("</div>\n</section>\n")
    parts.append("</main>\n")

    parts.append("</div>\n")

    # The window that shows the PDF.
    parts.append(
        '<div class="pdfview" id="pdfview" hidden>\n'
        '  <div class="pdfbox">\n'
        '    <div class="pdfhead">\n'
        '      <span class="pdfname" id="pdfname"></span>\n'
        '      <span class="pdfspacer"></span>\n'
        '      <a class="pdfopen" id="pdfopen" target="_blank" '
        'rel="noopener">新标签页打开</a>\n'
        '      <button class="pdfclose" id="pdfclose" type="button">'
        '关闭</button>\n'
        '    </div>\n'
        '    <iframe class="pdfframe" id="pdfframe" title="PDF"></iframe>\n'
        '  </div>\n'
        '</div>\n')

    parts.append(
        '<footer class="foot"><div class="wrap">'
        "绘本 AI 创作平台 · 分镜表分享"
        "</div></footer>\n")

    # The bar that saves the changes.  The file on the disk keeps its
    # changes to itself, so its bar says a different thing.
    if offline:
        hint = ("点文字就能改。改过的内容会用<strong>红色</strong>显示。"
                "这个文件里的改动<strong>只保存在你这台电脑上</strong>，"
                "不会回到服务器；点「下载改后的 HTML」把改好的文件发出去。")
    else:
        hint = ("点文字就能改。改过的内容会用<strong>红色</strong>显示，"
                "点「保存」后就会留在这一页里，"
                "别人再打开这一页看到的就是你保存的内容。")
    parts.append(
        '<div class="savebar"><div class="wrap">\n'
        f'<p class="hint">{hint}</p>\n'
        '<span class="status" id="saveStatus"></span>\n'
        '<button id="saveBtn" class="primary">保存</button>\n'
        '<button id="downloadBtn">下载改后的 HTML</button>\n'
        "</div></div>\n")

    parts.append(_SCRIPT.replace("__PAGE_ID__", page_id or "")
                 .replace("__OFFLINE__", "true" if offline else "false"))
    parts.append("</body>\n</html>\n")
    return "".join(parts)


# The little script of the page: it saves the changes.
_SCRIPT = """
<script>
(function () {
  var PAGE_ID = "__PAGE_ID__";
  var OFFLINE = __OFFLINE__;
  var btn = document.getElementById('saveBtn');
  var dlBtn = document.getElementById('downloadBtn');
  var status = document.getElementById('saveStatus');

  /* The window that shows the PDF. */
  var pdfView = document.getElementById('pdfview');
  var pdfFrame = document.getElementById('pdfframe');
  var pdfName = document.getElementById('pdfname');
  var pdfOpen = document.getElementById('pdfopen');
  var pdfClose = document.getElementById('pdfclose');

  function showPdf(src, name) {
    if (!pdfView) return;
    if (pdfName) pdfName.textContent = name || 'PDF';
    if (pdfFrame) pdfFrame.src = src;
    if (pdfOpen) {
      /* A PDF that is inside the file cannot be opened in a new tab, so
         it is downloaded instead. */
      if (src.indexOf('data:') === 0) {
        pdfOpen.href = src;
        pdfOpen.setAttribute('download', (name || 'book') + '.pdf');
        pdfOpen.textContent = '下载 PDF';
      } else {
        pdfOpen.href = src;
        pdfOpen.removeAttribute('download');
        pdfOpen.textContent = '新标签页打开';
      }
    }
    pdfView.hidden = false;
    document.body.style.overflow = 'hidden';
  }
  function hidePdf() {
    if (!pdfView) return;
    pdfView.hidden = true;
    if (pdfFrame) pdfFrame.src = '';
    document.body.style.overflow = '';
  }
  document.querySelectorAll('.pdfbtn').forEach(function (b) {
    b.addEventListener('click', function () {
      showPdf(b.getAttribute('data-pdf'), b.getAttribute('data-pdf-name'));
    });
  });
  if (pdfClose) pdfClose.addEventListener('click', hidePdf);
  if (pdfView) {
    pdfView.addEventListener('click', function (e) {
      /* Clicking on the dark area closes the window. */
      if (e.target === pdfView) hidePdf();
    });
  }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && pdfView && !pdfView.hidden) hidePdf();
  });

  /* The changes: which text of which shot was changed. */
  function collect() {
    var edits = {};
    document.querySelectorAll('article.card').forEach(function (card) {
      var book = card.getAttribute('data-book') || '';
      var shot = card.getAttribute('data-shot') || '0';
      card.querySelectorAll('.text[contenteditable]').forEach(function (el) {
        var key = el.getAttribute('data-key');
        var text = el.textContent.replace(/\\u00a0/g, ' ').trim();
        var old = el.getAttribute('data-original') || '';
        if (text === old) return;
        var name = book + ':' + shot;
        if (!edits[name]) edits[name] = {};
        edits[name][key] = text;
      });
    });
    return edits;
  }

  /* Remember what the text was when the page opened, so we can tell
     what was really changed. */
  function remember() {
    document.querySelectorAll('.text[contenteditable]').forEach(function (el) {
      el.setAttribute('data-original', el.textContent.trim());
    });
  }

  /* Show the changes in red as they are made. */
  function markChanged(el) {
    if (el.textContent.replace(/\\u00a0/g, ' ').trim() ===
        (el.getAttribute('data-original') || '')) {
      el.classList.remove('edited');
    } else {
      el.classList.add('edited');
    }
  }

  document.querySelectorAll('.text[contenteditable]').forEach(function (el) {
    el.addEventListener('input', function () { markChanged(el); });
    el.addEventListener('blur', function () {
      el.textContent = el.textContent.replace(/\\u00a0/g, ' ').trim();
      markChanged(el);
    });
    el.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') el.blur();
      e.stopPropagation();
    });
  });

  function say(text, cls) {
    status.textContent = text;
    status.className = 'status' + (cls ? ' ' + cls : '');
  }

  /* Where the changes are sent.

     The page is opened from the server, so the changes go back to the
     server and everybody who opens the page later sees them.  The file
     that was saved to the disk never talks to the server: there the
     changes are only kept on this computer. */
  function isOffline() {
    if (OFFLINE) return true;
    return !(location.protocol === 'http:' || location.protocol === 'https:');
  }

  /* Put the changes into the page on the disk, so the file that is
     sent on has the changes in it.  The file is a stand-alone one:
     when it is opened with a double click, it sees that it is not on
     the server, and keeps its changes to itself. */
  function downloadChanged() {
    /* The PDF is put into the file, so it can be looked at later on
       without the server. */
    var buttons = Array.prototype.slice.call(
      document.querySelectorAll('.pdfbtn'));
    var ready = buttons.map(function (b) {
      var src = b.getAttribute('data-pdf') || '';
      if (src.indexOf('data:') === 0) return Promise.resolve(b);
      return fetch(src).then(function (r) {
        if (!r.ok) throw new Error('PDF');
        return r.blob();
      }).then(function (blob) {
        return new Promise(function (res) {
          var fr = new FileReader();
          fr.onload = function () {
            b.setAttribute('data-pdf', fr.result);
            res(b);
          };
          fr.onerror = function () { res(b); };
          fr.readAsDataURL(blob);
        });
      }).catch(function () { return b; });
    });

    Promise.all(ready).then(function () {
      var blob = new Blob(
        ['<!DOCTYPE html>\\n' + document.documentElement.outerHTML],
        { type: 'text/html;charset=utf-8' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = document.title + '.html';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
      say('已下载改好的文件', 'ok');
    });
  }

  function save() {
    var edits = collect();

    /* The offline file: the changes stay on this computer. */
    if (isOffline()) {
      try {
        localStorage.setItem('shareEdits:' + PAGE_ID, JSON.stringify(edits));
      } catch (e) { /* the browser will not let us store it */ }
      say('已保存在这台电脑上（不会回到服务器）', 'ok');
      return;
    }

    btn.disabled = true;
    say('保存中…');
    fetch('/api/share-pages/' + PAGE_ID + '/edits', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ edits: edits }),
    }).then(function (r) {
      if (!r.ok) return r.json().then(function (e) { throw new Error(e.detail || '保存失败'); });
      return r.json();
    }).then(function () {
      say('已保存', 'ok');
      btn.disabled = false;
    }).catch(function (e) {
      say(e.message || '保存失败', 'err');
      btn.disabled = false;
    });
  }

  /* Put the changes that were made earlier back into the page. */
  function restore() {
    if (!isOffline()) return;
    var saved = null;
    try { saved = localStorage.getItem('shareEdits:' + PAGE_ID); } catch (e) { saved = null; }
    if (!saved) return;
    var edits;
    try { edits = JSON.parse(saved); } catch (e) { return; }
    document.querySelectorAll('article.card').forEach(function (card) {
      var book = card.getAttribute('data-book') || '';
      var shot = card.getAttribute('data-shot') || '0';
      var mine = edits[book + ':' + shot];
      if (!mine) return;
      card.querySelectorAll('.text[contenteditable]').forEach(function (el) {
        var key = el.getAttribute('data-key');
        if (Object.prototype.hasOwnProperty.call(mine, key)) {
          el.textContent = mine[key];
          el.classList.add('edited');
        }
      });
    });
  }

  if (btn) btn.addEventListener('click', save);
  if (dlBtn) dlBtn.addEventListener('click', downloadChanged);
  remember();
  restore();

  /* Mark the book you are looking at in the list on the left. */
  var links = Array.prototype.slice.call(
    document.querySelectorAll('.toc a[href^="#book-"]'));
  if (links.length && 'IntersectionObserver' in window) {
    var sections = links.map(function (a) {
      return document.getElementById(a.getAttribute('href').slice(1));
    }).filter(Boolean);
    var markActive = function (id) {
      links.forEach(function (a) {
        a.classList.toggle('active',
          a.getAttribute('href') === '#' + id);
      });
    };
    var seen = {};
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        seen[e.target.id] = e.isIntersecting ? e.intersectionRatio : 0;
      });
      /* The book that is the most visible one is the one that is marked. */
      var best = null, bestRatio = 0;
      Object.keys(seen).forEach(function (id) {
        if (seen[id] > bestRatio) { bestRatio = seen[id]; best = id; }
      });
      if (best) markActive(best);
    }, { rootMargin: '-10% 0px -60% 0px', threshold: [0, .25, .5, 1] });
    sections.forEach(function (s) { observer.observe(s); });
  }
})();
</script>
"""


def _render_card(shot, fields, book_id, shot_index):
    """One shot of the storyboard, as a card."""
    out = [f'    <article class="card" data-book="{_esc(book_id)}"'
           f' data-shot="{shot_index}">\n']
    # The pictures.
    if shot["pics"]:
        out.append('      <div class="figure">\n')
        for url in shot["pics"]:
            out.append(f'        <img src="{url}" alt="画面">\n')
        out.append(f'        <span class="no">{_esc(shot["no"])}</span>\n')
        out.append("      </div>\n")
    else:
        out.append('      <div class="figure empty">无画面'
                   f'<span class="no">{_esc(shot["no"])}</span></div>\n')

    # The text of the shot.  Every field can be edited right here.
    edited = shot.get("edited") or {}
    out.append('      <div class="body">\n')
    for key, label in fields:
        value = shot["cells"].get(key, "")
        was_edited = key in edited
        if was_edited:
            value = edited[key]
        if not str(value).strip():
            continue
        out.append('        <div class="field">\n')
        out.append(f'          <div class="label">{_esc(label)}</div>\n')
        # The text that was changed is written in red.
        cls = "text edited" if was_edited else "text"
        out.append(f'          <div class="{cls}" contenteditable="true" '
                   f'data-key="{_esc(key)}">{_esc(value)}</div>\n')
    out.append("      </div>\n")
    out.append("    </article>\n")
    return "".join(out)


_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0; background: #ffffff; color: #1f2430;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC",
               "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  line-height: 1.6;
}
.wrap { max-width: 1400px; margin: 0 auto; padding: 0 24px; }
.top { background: #f7f8fa; border-bottom: 1px solid #e3e6ec; padding: 32px 0 26px; }
.top h1 { margin: 0 0 6px; font-size: 26px; letter-spacing: .5px; }
.top .sub { margin: 0; color: #6b7383; font-size: 14px; }

/* The page: the list of the books on the left, the books on the right. */
.layout {
  display: flex; align-items: flex-start; gap: 34px;
  max-width: 1400px; margin: 0 auto; padding: 0 24px;
}
.books { flex: 1 1 auto; min-width: 0; }
/* The books take the whole room on the right of the list. */
.books .book .wrap { max-width: none; padding: 0; }

/* The list of the books, on the left. */
.toc {
  flex: 0 0 230px; width: 230px;
  position: sticky; top: 0;
  max-height: 100vh; overflow-y: auto;
  padding: 26px 0 30px;
}
.toc .wrap { padding: 0; }
.toc-title {
  display: block; font-size: 11px; color: #98a0b0;
  letter-spacing: 1px; margin: 0 0 12px 2px;
}
.toc a {
  display: flex; align-items: center; justify-content: space-between;
  gap: 10px; padding: 9px 13px; margin-bottom: 4px;
  border-radius: 10px; color: #3c4557; text-decoration: none;
  font-size: 13.5px; border: 1px solid transparent;
}
.toc a:hover { background: #f4f6fa; border-color: #e3e6ec; color: #1f2430; }
/* The book you are looking at. */
.toc a.active {
  background: #eef3ff; border-color: #c9d8ff; color: #1f2430;
  font-weight: 600;
}
.toc-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.toc-count { flex: 0 0 auto; font-size: 11px; color: #98a0b0; }

.book { padding: 34px 0 10px; }
.book:first-child { padding-top: 26px; }
.book h2 {
  margin: 0 0 4px; font-size: 21px;
  display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
}
.book .meta { margin: 0 0 18px; color: #8a92a3; font-size: 13px; }
.book .empty { color: #8a92a3; }

/* The button that shows the PDF the book was made from. */
.pdfbtn {
  font: inherit; font-size: 12.5px; line-height: 1;
  padding: 6px 13px; border-radius: 999px;
  border: 1px solid #d7dbe4; background: #f7f8fa; color: #3c4557;
  cursor: pointer; white-space: nowrap;
}
.pdfbtn:hover { border-color: #4a7dff; color: #1f2430; background: #eef3ff; }

/* The window that shows the PDF. */
.pdfview {
  position: fixed; inset: 0; z-index: 90;
  background: rgba(20, 25, 40, .55);
  display: flex; align-items: center; justify-content: center;
  padding: 32px;
}
.pdfview[hidden] { display: none; }
.pdfbox {
  background: #ffffff; border-radius: 14px; overflow: hidden;
  width: min(1000px, 100%); height: min(860px, 100%);
  display: flex; flex-direction: column;
  box-shadow: 0 24px 70px rgba(20, 25, 40, .35);
}
.pdfhead {
  display: flex; align-items: center; gap: 12px;
  padding: 12px 16px; border-bottom: 1px solid #e3e6ec;
  font-size: 13.5px; color: #3c4557;
}
.pdfname { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pdfspacer { flex: 1 1 auto; }
.pdfopen { color: #3c4557; text-decoration: none; }
.pdfopen:hover { color: #4a7dff; }
.pdfclose {
  font: inherit; font-size: 13px; padding: 5px 14px; border-radius: 8px;
  border: 1px solid #d7dbe4; background: #ffffff; color: #1f2430;
  cursor: pointer;
}
.pdfclose:hover { border-color: #4a7dff; }
.pdfframe { flex: 1 1 auto; width: 100%; border: 0; background: #f1f3f6; }
.grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
  gap: 20px;
}
.card {
  background: #ffffff; border: 1px solid #e3e6ec; border-radius: 14px;
  overflow: hidden; display: flex; flex-direction: column;
}
.card .figure { position: relative; background: #f1f3f6; }
.card .figure img { width: 100%; display: block; aspect-ratio: 16/9; object-fit: cover; }
.card .figure.empty {
  aspect-ratio: 16/9; display: grid; place-items: center;
  color: #98a0b0; font-size: 13px;
}
.card .no {
  position: absolute; left: 12px; top: 12px; z-index: 2;
  background: rgba(31,36,48,.72); color: #fff; font-size: 12px; font-weight: 600;
  padding: 3px 11px; border-radius: 20px;
}
.card .body { padding: 14px 16px 16px; display: grid; gap: 11px; }
.card .field { display: grid; gap: 3px; }
.card .label {
  font-size: 11px; color: #8a92a3; letter-spacing: .4px;
  display: flex; align-items: center; gap: 6px;
}
.card .label::before {
  content: ''; width: 3px; height: 11px; border-radius: 2px; background: #4a7dff;
}
.card .text {
  font-size: 13.5px; white-space: pre-wrap; word-break: break-word;
  color: #1f2430; border-radius: 6px; padding: 2px 4px; margin: -2px -4px;
  outline: none; min-height: 1.2em;
}
.card .text:focus { background: #f2f6ff; box-shadow: 0 0 0 2px #c9d8ff; }
/* What was changed is written in red. */
.card .text.edited { color: #d92d20; }
.foot {
  margin-top: 46px; padding: 22px 0 40px; border-top: 1px solid #e3e6ec;
  color: #8a92a3; font-size: 13px;
}
/* The bar that saves the changes. */
.savebar {
  position: fixed; left: 0; right: 0; bottom: 0; z-index: 50;
  background: #ffffff; border-top: 1px solid #e3e6ec;
  box-shadow: 0 -6px 20px rgba(20,25,40,.08);
  padding: 12px 0;
}
.savebar .wrap {
  display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
}
.savebar .hint { font-size: 13px; color: #6b7383; margin: 0; }
.savebar button {
  font: inherit; font-size: 14px; padding: 8px 22px; border-radius: 9px;
  border: 1px solid #d7dbe4; background: #ffffff; color: #1f2430;
  cursor: pointer;
}
.savebar button.primary {
  background: #4a7dff; border-color: #4a7dff; color: #ffffff; font-weight: 600;
}
.savebar button.primary:disabled { opacity: .55; cursor: default; }
.savebar .status { font-size: 13px; color: #6b7383; }
.savebar .status.ok { color: #128a4c; }
.savebar .status.err { color: #d92d20; }
@media (max-width: 900px) {
  /* On a narrow screen the list of the books goes to the top. */
  .layout { display: block; padding: 0 24px; }
  .toc {
    flex: none; width: auto; position: static; max-height: none;
    padding: 18px 0 0;
  }
  .toc .wrap { padding: 0; }
  .toc a { display: inline-flex; }
}
@media (max-width: 720px) {
  .grid { grid-template-columns: minmax(0, 1fr); }
  .layout { padding: 0 14px; }
  .wrap { padding: 0 14px; }
  .toc .wrap { padding: 0; }
  .savebar .wrap { padding: 0 14px; }
}
"""


# --------------------------------------------------------------------------
# Building and keeping the pages
# --------------------------------------------------------------------------

def build_page(project_ids, title=None, page_id=None):
    """Build a shared page with the storyboards of the given books.

    Returns the record of the page: its id, its title and the path of
    the file it was written to.
    """
    ids = [p for p in (project_ids or []) if p]
    if not ids:
        raise ValueError("请先选择至少一本绘本")

    if not title:
        title = "分镜表分享"
        if len(ids) == 1:
            one = project_service.get_project(ids[0])
            if one:
                title = one.get("name") + " · 分镜表"

    with _lock:
        pid = page_id or new_id()
        record = _write_page(pid, ids, title)
    return record


def _write_page(page_id, project_ids, title, offline=False):
    """Write the page file and remember it."""
    books = []
    for pid in project_ids:
        if not project_service.get_project(pid):
            continue
        # The file for the disk carries the PDF with it, so it can be
        # looked at without a server.
        books.append(book_data(pid, get_edits(page_id, pid),
                               with_pdf=offline))
    if not books:
        raise ValueError("找不到选中的绘本")

    html_text = _render_html(books, title, page_id, offline=offline)
    path = page_path(page_id)
    if offline:
        # The file for the disk goes next to the page, not over it.
        path = path[:-5] + ".offline.html"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_text)

    record = {
        "id": page_id,
        "title": title,
        "projects": [b["id"] for b in books],
        "created_at": now(),
        "bytes": len(html_text.encode("utf-8")),
        "path": path,
    }
    if offline:
        return record
    pages = db.get(NS_SHARE_PAGES, "pages", []) or []
    pages = [p for p in pages if p.get("id") != page_id]
    pages.append(record)
    db.put(NS_SHARE_PAGES, "pages", pages)
    return record


def share_pdf(project_id):
    """The PDF of a book, as it is shown in a shared page.

    The pages are drawn as small pictures, so the file is much lighter
    than the original but can still be looked at.
    """
    raw = _pdf_bytes(project_id)
    if not raw:
        return None
    slim = _slim_pdf(raw)
    return slim if slim else raw


def offline_page_html(page_id):
    """The HTML of a page as a file for the disk.

    The file never talks to the server: the changes made in it are
    only kept on the computer of the person who opened it.
    """
    record = get_page(page_id)
    if not record:
        return None
    with _lock:
        offline = _write_page(page_id, record.get("projects") or [],
                              record.get("title") or "分镜表分享", offline=True)
    path = offline.get("path") or ""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def rebuild_page(page_id):
    """Write the page again, with the changes that were made in it.

    The changes are written into the page, so whoever opens the page
    later sees them.
    """
    record = get_page(page_id)
    if not record:
        return None
    with _lock:
        return _write_page(page_id, record.get("projects") or [],
                           record.get("title") or "分镜表分享")


def refresh_pages(project_id):
    """Write the pages of a book again.

    The page shows the fields the book shows, so when the fields of the
    book change, the page has to be written again too.
    """
    with _lock:
        for record in db.get(NS_SHARE_PAGES, "pages", []) or []:
            if project_id not in (record.get("projects") or []):
                continue
            try:
                _write_page(record["id"], record.get("projects") or [],
                            record.get("title") or "分镜表分享")
            except Exception:
                # A page that cannot be written does not stop the others.
                continue


# --------------------------------------------------------------------------
# The changes people made in the pages
# --------------------------------------------------------------------------

def get_edits(page_id, project_id=None):
    """The changes that were made in a page.

    The changes are kept per book, so one page can hold several books.
    """
    all_edits = db.get(NS_SHARE_EDITS, page_id, {}) or {}
    if project_id:
        return all_edits.get(project_id) or {}
    return all_edits


def save_edits(page_id, edits):
    """Remember the changes that were made in a page.

    `edits` maps "book id:shot number" to the fields that were changed
    in that shot.
    """
    if not get_page(page_id):
        raise ValueError("找不到这个分享页")
    with _lock:
        all_edits = db.get(NS_SHARE_EDITS, page_id, {}) or {}
        for name, fields in (edits or {}).items():
            if not isinstance(fields, dict):
                continue
            book, _, shot = str(name).partition(":")
            if not book:
                continue
            per_book = all_edits.get(book) or {}
            per_book[str(shot)] = {k: str(v) for k, v in fields.items()}
            all_edits[book] = per_book
        db.put(NS_SHARE_EDITS, page_id, all_edits)
    return all_edits


def list_pages():
    """Every shared page, newest first."""
    pages = db.get(NS_SHARE_PAGES, "pages", []) or []
    out = []
    for p in pages:
        if not os.path.isfile(p.get("path") or ""):
            continue
        out.append(p)
    return sorted(out, key=lambda p: p.get("created_at", ""), reverse=True)


def get_page(page_id):
    pages = db.get(NS_SHARE_PAGES, "pages", []) or []
    for p in pages:
        if p.get("id") == page_id:
            return p
    return None


def delete_page(page_id):
    with _lock:
        pages = db.get(NS_SHARE_PAGES, "pages", []) or []
        kept = []
        removed = False
        for p in pages:
            if p.get("id") == page_id:
                removed = True
                try:
                    os.remove(p.get("path") or "")
                except OSError:
                    pass
                continue
            kept.append(p)
        db.put(NS_SHARE_PAGES, "pages", kept)
        return removed


def page_html(page_id):
    """The HTML of a shared page."""
    record = get_page(page_id)
    if not record:
        return None
    path = record.get("path") or ""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None
