"""Export the storyboard sheet as a PDF file.

The sheet is drawn with PyMuPDF.  The default layout puts one shot on
every page: the picture on the left, the script on the right.  A grid
layout (several shots next to each other) is possible as well.  Chinese
text works because the font below can draw it.
"""

import io
import os

import fitz  # PyMuPDF

from . import config
from . import storage_service

# A4 in points.
PAGE_W, PAGE_H = 595.0, 842.0
MARGIN = 36.0

# The font that can draw Chinese text.
#
# PyMuPDF's built-in "china-s" is a *full-width* font: every Latin letter
# is drawn as wide as a Chinese character, so English text like "Look
# out!" comes out with huge gaps between the words.  We use a real
# proportional font instead (Arial Unicode MS on macOS, Noto Sans CJK on
# Linux), and fall back to the built-in one when it is not available.
CJK_FONT = "china-s"
_CJK_FONT_FILE = "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
_CJK_FONT_ALIAS = "ArialUni"

# Fonts to try, in order.  The first one that exists is used.
#
# The Linux paths matter for the server: on Debian / Ubuntu the Chinese
# fonts are installed with "fonts-noto-cjk" (or "fonts-wqy-zenhei"),
# and they are the only ones that draw Chinese on a headless server.
_CJK_FONT_CANDIDATES = [
    # macOS
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "ArialUni"),
    ("/System/Library/Fonts/Hiragino Sans GB.ttc", "HiraginoGB"),
    ("/Library/Fonts/Arial Unicode.ttf", "ArialUni"),
    # Linux (Debian / Ubuntu: fonts-noto-cjk)
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "NotoCJK"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf", "NotoCJK"),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", "NotoCJK"),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", "NotoCJK"),
    # Linux (Debian / Ubuntu: fonts-wqy-zenhei, fonts-wqy-microhei)
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "WQY"),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", "WQY"),
    ("/usr/share/fonts/wqy-zenhei/wqy-zenhei.ttc", "WQY"),
    # Other distributions
    ("/usr/share/fonts/truetype/arphic/uming.ttc", "ARphic"),
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", "DroidFallback"),
    ("/usr/share/fonts/adobe-source-han-sans/SourceHanSansSC-Regular.otf",
     "SourceHan"),
]


def _pick_font():
    """Return (alias, path) of the font to draw the text with."""
    for path, alias in _CJK_FONT_CANDIDATES:
        if os.path.exists(path):
            return alias, path
    return None, None


def _load_font(path):
    """Open a font file, whatever kind it is.

    Returns None when PyMuPDF cannot read it, so the caller falls back
    to the built-in font instead of crashing.
    """
    if not path:
        return None
    try:
        # A .ttc holds several fonts in one file; PyMuPDF opens the
        # first one of them, which is the Simplified Chinese one on the
        # fonts listed above.
        return fitz.Font(fontfile=path)
    except Exception:
        return None


FONT_ALIAS, FONT_PATH = _pick_font()

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}

# The metrics of the chosen font, used to measure the text.
_MEASURE = _load_font(FONT_PATH)


def _text_width(text, font, size):
    """How wide a piece of text is, in points."""
    if _MEASURE is not None:
        try:
            return _MEASURE.text_length(text or "", fontsize=size)
        except Exception:
            pass
    try:
        return fitz.get_text_length(text or "", fontname=font, fontsize=size)
    except Exception:
        return len(text or "") * size * 0.6


def _wrap(text, font, size, width):
    """Break a text into lines that fit into the given width.

    Words are kept together when they fit, so an English sentence breaks
    at a space instead of in the middle of a word.
    """
    text = (text or "").replace("\r", "")
    lines = []
    for paragraph in text.split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        # Chinese has no spaces, so it may be broken anywhere.  Latin
        # text is broken at spaces.
        chunks = []
        buf = ""
        for ch in paragraph:
            if _is_cjk(ch):
                if buf:
                    chunks.append(buf)
                    buf = ""
                chunks.append(ch)
            elif ch == " ":
                if buf:
                    chunks.append(buf)
                    buf = ""
                chunks.append(" ")
            else:
                buf += ch
        if buf:
            chunks.append(buf)

        current = ""
        for chunk in chunks:
            # A space at the start of a line is dropped.
            if not current and chunk == " ":
                continue
            trial = current + chunk
            if _text_width(trial, font, size) > width and current:
                lines.append(current.rstrip())
                current = "" if chunk == " " else chunk
            else:
                current = trial
        if current:
            lines.append(current.rstrip())
    return lines


def _is_cjk(ch):
    """Is this character one that may be broken anywhere?"""
    code = ord(ch)
    return (
        0x3000 <= code <= 0x303F      # CJK punctuation
        or 0x3400 <= code <= 0x4DBF   # extension A
        or 0x4E00 <= code <= 0x9FFF   # the main block
        or 0xF900 <= code <= 0xFAFF   # compatibility
        or 0xFF00 <= code <= 0xFF60   # full-width forms
        or 0xFFE0 <= code <= 0xFFE6
    )


def _to_rgb(pix):
    """A picture without an alpha channel, so JPEG can be made from it.

    A transparent PNG has no colour behind it, so JPEG cannot be made
    from it.  Such a picture is returned unchanged and goes into the
    PDF as a PNG, where the transparency is kept.
    """
    try:
        if pix.alpha:
            return None
        if pix.colorspace is not None and pix.colorspace.n > 3:
            return fitz.Pixmap(fitz.csRGB, pix)
        return pix
    except Exception:
        return None


def _shrink(pix, target_width):
    """Scale a picture down to the given width.

    Only the pixels are changed here.  The JPEG encoding happens once,
    in the caller, so the picture is not compressed twice — that is what
    made the pictures in the PDF look blurry.
    """
    try:
        w, h = pix.width, pix.height
        if w <= target_width or w <= 0:
            return pix
        target_h = max(1, int(h * target_width / w))
        small = fitz.Pixmap(pix, target_width, target_h)
        if small.colorspace and small.colorspace.n > 3:
            small = fitz.Pixmap(fitz.csRGB, small)
        return small
    except Exception:
        return pix


def _find_image(project_id, name):
    """Locate a picture of this book on disk.

    The picture may live in the object storage instead of the disk — so
    when it is not on the disk it is fetched from there.  Without this
    the exported PDF would have empty frames after the files were moved
    to COS and the local copies were deleted.
    """
    if not name:
        return None
    safe = os.path.basename(str(name))
    ext = os.path.splitext(safe)[1].lower()
    if ext not in IMAGE_EXT:
        return None
    folder = config.project_generated_dir(project_id)
    path = os.path.join(folder, safe)
    return storage_service.local_path(path, project_id)


def build_pdf(rows, images, fields, project_id=None, title="分镜表",
              visible=None, cols=3, per_page=6):
    """Build the PDF and return it as bytes.

    `rows`     — the script rows (dicts with the field keys).
    `images`   — a list per row of the picture file names.
    `fields`   — a list of (key, label) pairs, in column order.
    `visible`  — the keys that should be shown.  `None` means all of them.
    `cols`     — how many shots sit next to each other in a row.
    `per_page` — how many shots fit on one page (cols * 2 by default).
    """
    doc = fitz.open()
    font = CJK_FONT

    def key_of(field):
        return field[0] if isinstance(field, (tuple, list)) else field["key"]

    def label_of(field):
        return field[1] if isinstance(field, (tuple, list)) else field["label"]

    # Only the fields the user chose to show go into the PDF.
    if visible is None:
        shown_fields = list(fields)
        wanted_keys = {key_of(f) for f in fields}
    else:
        wanted = set(visible)
        shown_fields = [f for f in fields if key_of(f) in wanted]
        wanted_keys = wanted

    # The number names the shot in the card header, so it is not repeated
    # as a label under the picture.  The page reference sits in the header
    # too, next to the number.
    body_fields = [f for f in shown_fields
                   if key_of(f) not in ("no", "page")]

    cols = max(1, int(cols or 3))
    per_page = max(cols, int(per_page or cols * 2))
    # How many rows of shots fit on one page.
    rows_per_page = max(1, per_page // cols)

    # The page is landscape, so several cards fit next to each other.
    page_w, page_h = PAGE_H, PAGE_W

    # The margins are small, so the cards are as big as possible.
    margin = 26.0
    gap = 9.0
    card_w = (page_w - 2 * margin - gap * (cols - 1)) / cols
    # The room a page has for its header and its rows of cards.
    avail_h = page_h - (margin + 20) - margin - gap
    card_h = avail_h / rows_per_page

    # One shot alone on a page: the card is wide and short, so the
    # picture goes to the left of the text instead of on top of it.
    side_by_side = (cols == 1 and rows_per_page == 1)

    # The size of the text in the cards.  It is small, but everything has
    # to fit: the picture and the whole script.  When a shot is alone on
    # a page there is much more room, so the text may be bigger.
    size = 7.0
    line_h = 8.6
    label_size = 6.5
    if side_by_side:
        size = 10.0
        line_h = 12.5
        label_size = 9.0

    # The proportional CJK font, so the Latin text does not come out
    # with huge gaps between the words.
    font = FONT_ALIAS if FONT_PATH else CJK_FONT

    # The room inside a card that the text may use.
    if side_by_side:
        pic_col_w = card_w * 0.42
        text_dx = pic_col_w + gap
        text_w = card_w - pic_col_w - gap - 8
    else:
        pic_col_w = card_w - 8
        text_dx = 4
        text_w = card_w - 8

    # The label of a field sits on the left of its value, so a field only
    # costs the room its text really needs.
    label_w = 0.0
    for f in body_fields:
        label_w = max(label_w, _text_width(label_of(f), font, label_size))
    label_w = min(label_w + 4, text_w * 0.30)

    def wrap_fields(row, fsize=None, flh=None, tw=None, lw=None):
        """The fields of a shot, each one wrapped into lines."""
        fsize = size if fsize is None else fsize
        lw = label_w if lw is None else lw
        tw = text_w if tw is None else tw
        row = row or {}
        items = []
        for field in body_fields:
            value = str(row.get(key_of(field)) or "").strip()
            if not value:
                continue
            items.append((label_of(field),
                          _wrap(value, font, fsize, tw - lw - 4)))
        return items

    def text_height(items, lh=None):
        """How much room the text of a shot needs."""
        lh = line_h if lh is None else lh
        return sum(len(lines) * lh + 3 for _label, lines in items)

    def draw_shot(page, x0, y0, w, h, row, index, items, pic_h,
                  fsize=None, lh=None, lw=None, side=None,
                  pic_col=None, text_dx_=None):
        """Draw one shot: the picture and the script of the shot."""
        fsize = size if fsize is None else fsize
        lh = line_h if lh is None else lh
        lw = label_w if lw is None else lw
        side = side_by_side if side is None else side
        pcol = pic_col_w if pic_col is None else pic_col
        tdx = text_dx if text_dx_ is None else text_dx_
        row = row or {}
        files = images[index] if index < len(images) else []
        if isinstance(files, str):
            files = [files]
        files = [f for f in (files or []) if f]

        # A thin frame around the card.
        page.draw_rect(fitz.Rect(x0, y0, x0 + w, y0 + h),
                       color=(0.85, 0.85, 0.85), width=0.6)

        # The shot number in the top left corner, and the page it comes
        # from in the top right corner.
        no = str(row.get("no") or (index + 1))
        page.insert_text((x0 + 5, y0 + 11), f"第 {no} 镜",
                         fontname=font, fontsize=9,
                         color=(0.1, 0.1, 0.1))
        page_ref = str(row.get("page") or "").strip()
        if page_ref and "page" in wanted_keys:
            label = "对应页数"
            pw2 = _text_width(label, font, 6.0)
            vw = _text_width(page_ref, font, 7.0)
            page.insert_text((x0 + w - 5 - vw, y0 + 10), page_ref,
                             fontname=font, fontsize=7.0,
                             color=(0.35, 0.35, 0.35))
            page.insert_text((x0 + w - 5 - vw - pw2 - 3, y0 + 10), label,
                             fontname=font, fontsize=6.0,
                             color=(0.55, 0.55, 0.55))

        # The picture(s) of the shot.  It keeps its aspect ratio.
        pic_y = y0 + 15
        if files:
            paths = [p for p in (_find_image(project_id, f) for f in files) if p]
            if paths:
                igap = 3.0
                avail = pcol - igap * (len(paths) - 1)
                each = max(30.0, avail / len(paths))
                for i, p in enumerate(paths):
                    try:
                        pix = fitz.Pixmap(p)
                        pw, ph = pix.width, pix.height
                        if ph <= 0:
                            continue
                        scale = min(each / pw, pic_h / ph)
                        dw, dh = pw * scale, ph * scale
                        ix = x0 + 4 + i * (each + igap)
                        # The picture is embedded at 4x the size it gets
                        # on the page, so it stays sharp when the PDF is
                        # zoomed in or printed.  The JPEG is encoded
                        # exactly once, at a high quality — encoding it
                        # twice is what made it look blurry.
                        dpi = 288
                        target_w = max(1, int(dw / 72.0 * dpi))
                        target_h = max(1, int(dh / 72.0 * dpi))
                        if pix.width > target_w:
                            small = _shrink(pix, target_w)
                        else:
                            small = pix
                        rgb = _to_rgb(small)
                        if rgb is None:
                            # A picture with transparency stays a PNG.
                            page.insert_image(
                                fitz.Rect(ix, pic_y, ix + dw, pic_y + dh),
                                pixmap=small)
                        else:
                            data = rgb.tobytes("jpeg", jpg_quality=95)
                            page.insert_image(
                                fitz.Rect(ix, pic_y, ix + dw, pic_y + dh),
                                stream=data)
                    except Exception:
                        continue

        # The script of the shot, in full.  Every field is drawn with
        # all of its text.
        if side:
            # The text stands next to the picture.
            tx = x0 + tdx
            ty = y0 + 15
        else:
            tx = x0 + 4
            ty = y0 + 15 + pic_h + 3
        for label, lines in items:
            for i, line in enumerate(lines):
                yy = ty + (i + 1) * lh
                page.insert_text((tx + lw + 4, yy - 2), line,
                                 fontname=font, fontsize=fsize,
                                 color=(0, 0, 0))
            # The label sits on the first line of the value.
            page.insert_text((tx, ty + lh - 2), label,
                             fontname=font, fontsize=fsize,
                             color=(0.35, 0.35, 0.35))
            ty += len(lines) * lh + 3

    # ------------------------------------------------------------------
    # The shots.  They are laid out in a grid.  When there is only one
    # shot on a page the picture stands next to the script, and the text
    # is as big as it can be while still fitting on the page.
    # ------------------------------------------------------------------
    def fit_one(row, box_w, box_h, pic_col):
        """Find the biggest text that fits in the box next to a picture.

        Returns (fsize, lh, lw, items, pic_h).
        """
        tw = box_w - pic_col - gap - 8
        best = None
        for fsize, flh in ((10.0, 12.5), (9.0, 11.2), (8.0, 10.0),
                           (7.0, 8.6), (6.5, 8.0), (6.0, 7.4),
                           (5.5, 6.8), (5.0, 6.2)):
            lw = min(max([_text_width(label_of(f), font, fsize)
                          for f in body_fields] or [0.0]) + 4, tw * 0.30)
            items = wrap_fields(row, fsize=fsize, lw=lw, tw=tw)
            need = text_height(items, flh)
            if need <= box_h - 20:
                return fsize, flh, lw, items, box_h - 20
            best = (fsize, flh, lw, items, max(40.0, box_h - need - 10))
        return best

    def new_page():
        page = doc.new_page(width=page_w, height=page_h)
        # Embed the proportional CJK font, so the Latin text does not
        # come out with huge gaps between the words.
        if FONT_PATH:
            try:
                page.insert_font(fontname=FONT_ALIAS, fontfile=FONT_PATH)
            except Exception:
                pass
        return page

    top = margin + 20
    page_no = 0
    total_pages = 0

    if side_by_side:
        # One shot on every page: the picture on the left, the script on
        # the right.
        total_pages = len(rows)
        for index, row in enumerate(rows):
            page = new_page()
            page_no += 1
            no = str((row or {}).get("no") or (index + 1))
            page.insert_text((margin, margin + 4), f"{title} — 第 {no} 镜",
                             fontname=font, fontsize=13, color=(0, 0, 0))

            box_w = page_w - 2 * margin
            box_h = page_h - top - margin
            pic_col = box_w * 0.40
            fsize, flh, lw, items, pic_h = fit_one(row, box_w, box_h, pic_col)
            draw_shot(page, margin, top, box_w, box_h, row, index,
                      items, pic_h, fsize=fsize, lh=flh, lw=lw, side=True,
                      pic_col=pic_col, text_dx_=pic_col + gap)

            page.insert_text((page_w / 2 - 30, page_h - 14),
                             f"{page_no} / {total_pages}",
                             fontname=font, fontsize=8, color=(0.5, 0.5, 0.5))
        out = io.BytesIO()
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.save(out, deflate=True, garbage=4)
        doc.close()
        return out.getvalue()

    # The text of every shot is measured first.
    all_items = [wrap_fields(row) for row in rows]
    all_need = [text_height(items) for items in all_items]

    # A shot fits into a cell when its text leaves room for a picture.
    # Inside a cell there is the header (15pt), the picture and the text.
    min_pic = 50.0
    header_h = 18.0
    cell_limit = card_h - header_h - min_pic

    # The shots that go into the grid, and the ones that get their own page.
    grid = []
    big = []
    for i, need in enumerate(all_need):
        if need <= cell_limit:
            grid.append(i)
        else:
            big.append(i)

    # The grid pages.
    for start in range(0, len(grid), per_page):
        chunk = grid[start:start + per_page]
        page = new_page()
        page_no += 1
        total_pages += 1

        # The head of the page: the book and the range of shots on it.
        head = f"{title} — 第 {chunk[0] + 1} – {chunk[-1] + 1} 镜"
        page.insert_text((margin, margin + 4), head, fontname=font,
                         fontsize=13, color=(0, 0, 0))

        # The picture of every cell on this page is the same size, so the
        # cards line up.
        need_here = max(all_need[i] for i in chunk)
        pic_h = max(min_pic, min(card_h - header_h - need_here, 165.0))

        for n, index in enumerate(chunk):
            col = n % cols
            line = n // cols
            x0 = margin + col * (card_w + gap)
            y0 = top + line * (card_h + gap)
            draw_shot(page, x0, y0, card_w, card_h, rows[index], index,
                      all_items[index], pic_h)

        # A footer with the page number.
        page.insert_text((page_w / 2 - 30, page_h - 14),
                         f"{page_no} / {total_pages + len(big)}",
                         fontname=font, fontsize=8, color=(0.5, 0.5, 0.5))

    # The shots that need a whole page.
    for index in big:
        page = new_page()
        page_no += 1
        total_pages += 1
        row = rows[index]
        no = str((row or {}).get("no") or (index + 1))
        page.insert_text((margin, margin + 4), f"{title} — 第 {no} 镜",
                         fontname=font, fontsize=13, color=(0, 0, 0))

        # A full page: the picture on the left, the script on the right.
        full_w = page_w - 2 * margin
        full_h = page_h - top - margin
        pic_col = full_w * 0.40
        fsize, flh, lw, items, pic_room = fit_one(row, full_w, full_h,
                                                  pic_col)
        draw_shot(page, margin, top, full_w, full_h, row, index,
                  items, pic_room, fsize=fsize, lh=flh, lw=lw, side=True,
                  pic_col=pic_col, text_dx_=pic_col + gap)

        page.insert_text((page_w / 2 - 30, page_h - 14),
                         f"{page_no} / {total_pages}",
                         fontname=font, fontsize=8, color=(0.5, 0.5, 0.5))

    out = io.BytesIO()
    # Subset the embedded font, so the PDF does not carry the whole
    # font file.  deflate shrinks the streams, garbage=4 drops the
    # unused images.
    try:
        doc.subset_fonts()
    except Exception:
        pass
    doc.save(out, deflate=True, garbage=4)
    doc.close()
    return out.getvalue()


def render_png_pages(pdf_bytes, dpi=200):
    """Turn the pages of a PDF into PNG pictures.

    Returns a list of (name, bytes).  The name is the page number, so
    the files can be put into a ZIP in the right order.
    """
    pages = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        for index in range(doc.page_count):
            pix = doc[index].get_pixmap(dpi=dpi)
            pages.append((f"第 {index + 1} 页.png", pix.tobytes("png")))
    finally:
        doc.close()
    return pages
