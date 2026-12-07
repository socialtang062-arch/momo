"""Combine several generated images into one stitched canvas."""

import os
import uuid

from PIL import Image, ImageDraw, ImageFont

from . import config
from . import storage_service

BG = (242, 242, 245)
PAD = 24
GUTTER = 20


def _load_font(size):
    for path in (
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _resolve(path, project_id=None):
    """Find an image file, preferring the folder of this book.

    A file that is not on the disk may still be in the object storage,
    so it is fetched from there before it is given up on.
    """
    if os.path.isfile(path):
        return path
    bases = [
        config.project_generated_dir(project_id),
        config.project_pages_dir(project_id),
        config.project_montages_dir(project_id),
        config.GENERATED_DIR,
        config.PAGES_DIR,
        config.MONTAGE_DIR,
    ]
    for base in bases:
        cand = os.path.join(base, path)
        if os.path.isfile(cand):
            return cand
        # Not on the disk: it may be in the object storage.
        found = storage_service.local_path(cand, project_id)
        if found:
            return found
    raise FileNotFoundError(path)


def stitch(paths, out_name=None, mode="vertical", bg=BG, gutter=0,
           out_dir=None, project_id=None, labels=None):
    """Join several images into ONE picture.

    Unlike `montage` (a grid of separate pictures) this puts the images
    together edge to edge, so the result reads as a single, continuous
    picture.  That is what the user wants when the pages of a book are
    stitched back together into the whole book.

    mode:
        'vertical'   — one below the other (the usual book layout)
        'horizontal' — one next to the other
        'grid'       — a grid of columns (like a montage, but touching)
    """
    images = []
    for p in paths:
        img = Image.open(_resolve(p, project_id)).convert("RGB")
        images.append(img)
    if not images:
        raise ValueError("no images to stitch")
    if len(images) == 1:
        mode = "single"

    if mode == "single":
        canvas = images[0].copy()
    elif mode == "horizontal":
        height = max(img.height for img in images)
        width = sum(img.width for img in images) + gutter * (len(images) - 1)
        canvas = Image.new("RGB", (width, height), bg)
        x = 0
        for img in images:
            # Centre the shorter picture in its slot.
            canvas.paste(img, (x, (height - img.height) // 2))
            x += img.width + gutter
    elif mode == "grid":
        cols = 2 if len(images) >= 2 else 1
        rows = (len(images) + cols - 1) // cols
        cell_w = max(img.width for img in images)
        cell_h = max(img.height for img in images)
        width = cols * cell_w + gutter * (cols - 1)
        height = rows * cell_h + gutter * (rows - 1)
        canvas = Image.new("RGB", (width, height), bg)
        for i, img in enumerate(images):
            r, c = divmod(i, cols)
            canvas.paste(img, (c * (cell_w + gutter) + (cell_w - img.width) // 2,
                               r * (cell_h + gutter) + (cell_h - img.height) // 2))
    else:
        # vertical: the pages of a book, one under the other
        width = max(img.width for img in images)
        height = sum(img.height for img in images) + gutter * (len(images) - 1)
        canvas = Image.new("RGB", (width, height), bg)
        y = 0
        for img in images:
            # A page that is narrower than the widest one is centred, so
            # the pictures line up instead of hugging the left edge.
            canvas.paste(img, ((width - img.width) // 2, y))
            y += img.height + gutter

    out_dir = out_dir or config.MONTAGE_DIR
    os.makedirs(out_dir, exist_ok=True)
    name = out_name or f"stitched_{uuid.uuid4().hex[:8]}.png"
    out_path = os.path.join(out_dir, name)
    canvas.save(out_path, "PNG")
    try:
        from . import storage_service
        storage_service.upload(out_path, project_id)
    except Exception:
        pass
    url = (f"/files/montages/{project_id}/{name}" if project_id
           else f"/files/montages/{name}")
    return {
        "file": name,
        "path": out_path,
        "url": url,
        "width": canvas.width,
        "height": canvas.height,
        "count": len(images),
        "mode": mode,
        "sources": [os.path.basename(str(p)) for p in paths],
        "labels": list(labels or []),
    }


def montage(paths, out_name=None, cols=None, labels=None, bg=BG,
            out_dir=None, project_id=None):
    """Tile images into a single PNG with a clean studio backdrop."""
    images = []
    for p in paths:
        img = Image.open(_resolve(p, project_id)).convert("RGB")
        images.append(img)
    if not images:
        raise ValueError("no images to montage")

    n = len(images)
    if cols is None:
        cols = 3 if n >= 3 else n
    cols = max(1, min(cols, n))
    rows = (n + cols - 1) // cols

    cell_w = max(img.width for img in images)
    cell_h = max(img.height for img in images)

    label_h = 34
    width = PAD * 2 + cols * cell_w + (cols - 1) * GUTTER
    height = PAD * 2 + rows * (cell_h + label_h) + (rows - 1) * GUTTER

    canvas = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(canvas)
    font = _load_font(20)

    for i, img in enumerate(images):
        r, c = divmod(i, cols)
        x = PAD + c * (cell_w + GUTTER)
        y = PAD + r * (cell_h + label_h + GUTTER)
        # Letterbox each image inside the cell so the grid stays tidy.
        scale = min(cell_w / img.width, cell_h / img.height)
        size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
        fitted = img.resize(size, Image.LANCZOS)
        canvas.paste(fitted, (x + (cell_w - size[0]) // 2, y))
        draw.rectangle(
            [x, y, x + cell_w, y + cell_h],
            outline=(205, 205, 212), width=1,
        )
        if labels and i < len(labels) and labels[i]:
            draw.text((x + 4, y + cell_h + 6), str(labels[i]), fill=(90, 90, 100),
                      font=font)

    out_dir = out_dir or config.MONTAGE_DIR
    os.makedirs(out_dir, exist_ok=True)
    name = out_name or f"montage_{uuid.uuid4().hex[:8]}.png"
    out_path = os.path.join(out_dir, name)
    canvas.save(out_path, "PNG")
    # The picture also goes to the object storage.
    try:
        from . import storage_service
        storage_service.upload(out_path, project_id)
    except Exception:
        pass
    url = (f"/files/montages/{project_id}/{name}" if project_id
           else f"/files/montages/{name}")
    return {
        "file": name,
        "path": out_path,
        "url": url,
        "width": canvas.width,
        "height": canvas.height,
        "count": n,
    }
