"""Turn a storyboard Markdown script into structured shot rows.

The text model returns free-form Markdown.  This module makes a best effort to
pull the per-shot fields out of it so the storyboard sheet can show them in
columns.  Anything it cannot find stays empty and is editable by hand.

Formats that are understood:

1. A Markdown table whose header carries the known column names.
2. Sections headed by ``## SHOT 01 ...`` or ``## 第 3 页`` followed by
   ``- 景别: 远景`` / ``**画面描述：** ...`` style labelled lines.
3. Plain labelled lines without any heading at all.
"""

import re

# The fields the program itself needs, no matter what the script says.
#
# "时长" decides how long the video of a shot is and "对应页数" decides
# where the shot sits in the book.  They are always there, even when the
# script does not have them.
CORE_KEYS = ("no", "duration", "page")

# The columns the storyboard sheet has when the script does not say
# otherwise — the fallback for a script without a table.
FIELDS = [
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

# The columns the program always needs, in the order they are shown.
CORE_FIELDS = [
    ("no", "编号"),
    ("duration", "时长"),
    ("page", "对应页数"),
]

# Field labels we look for, mapped to our column keys.
LABELS = {
    "编号": "no",
    "镜号": "no",
    "镜次": "no",
    "序号": "no",
    "shot": "no",
    "时长": "duration",
    "duration": "duration",
    "角色微动作和运镜": "action",
    "角色微动作": "action",
    "微动作": "action",
    "动作": "action",
    "action": "action",
    "对白": "dialogue",
    "台词": "dialogue",
    "对话": "dialogue",
    "dialogue": "dialogue",
    "景别": "shot_size",
    "shot size": "shot_size",
    "shotsize": "shot_size",
    "核心描述": "core",
    "画面描述": "core",
    "画面": "core",
    "描述": "core",
    "内容": "core",
    "description": "core",
    "旁白": "narration",
    "narration": "narration",
    "音效": "audio",
    "音效与配音": "audio",
    "配音": "audio",
    "声音": "audio",
    "audio": "audio",
    "镜头设计": "camera",
    "镜头运动": "camera",
    "构图与运镜": "camera",
    "运镜": "camera",
    "镜头": "camera",
    "camera": "camera",
    "人物情绪": "emotion",
    "情绪": "emotion",
    "情绪氛围": "emotion",
    "emotion": "emotion",
    "备注": "note",
    "note": "note",
    "notes": "note",
    "注释": "note",
    "对应页数": "page",
    "页数": "page",
    "对应页": "page",
    "页码": "page",
    "page": "page",
    "pages": "page",
}

# Alternative labels that should be merged into an existing column instead of
# starting a new one (e.g. "文字" holds the dialogue, "构图" the camera work).
ALIASES = {
    "文字": "dialogue",
    "对白内容": "dialogue",
    "台词内容": "dialogue",
    "画面构成": "camera",
    "构图": "camera",
    "视角": "camera",
    "音效与音乐": "audio",
    "音乐": "audio",
    "背景音乐": "audio",
    "旁白（陈述语）": "narration",
    "陈述语": "narration",
}
# The order the columns appear in, used as a positional fallback.
KEY_ORDER = [k for k, _ in FIELDS]

_SHOT_HEAD = re.compile(
    r"^#{1,6}\s*(?:shot|镜号|镜头|分镜|第)?\s*([0-9]{1,3})\s*"
    r"(?:页)?\s*[:.、)）\-]?\s*(.*)$",
    re.IGNORECASE,
)
_LABEL_LINE = re.compile(
    r"^\s*(?:[-*·]\s*)?(?:\*\*|__)?\s*([^:*_]{1,14}?)\s*(?:\*\*|__)?\s*[:：]\s*(.*)$"
)
_MD_TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
# Some scripts use the full-width pipe "｜" as the column separator
# (models often produce it).  Such a line is treated as a table row too.
_MD_TABLE_ROW_FW = re.compile(r"^\s*[｜|](.+)[｜|]\s*$")
# A separator row like "| --- | :---: |".  It needs at least one dash so a
# blank row ("|  |  |") is not mistaken for a separator.
_MD_TABLE_SEP = re.compile(r"^\s*\|[\s:|]*-[\s:\-|]*\|\s*$")
_MD_TABLE_SEP_FW = re.compile(r"^\s*[｜|][\s｜|]*-[\s｜|\-]*[｜|]\s*$")


def _is_table_row(line):
    """Is this Markdown line a table row?  (Also accepts "｜" as separator.)"""
    return bool(_MD_TABLE_ROW.match(line) or _MD_TABLE_ROW_FW.match(line))


def _is_table_sep(line):
    """Is this line the "---" separator under a table header?"""
    return bool(_MD_TABLE_SEP.match(line) or _MD_TABLE_SEP_FW.match(line))


def _split_cells(line):
    """Split a table row into its cells.

    Both the normal pipe "|" and the full-width pipe "｜" are accepted as
    separators, because models sometimes write the full-width one.  A
    pipe that was escaped in the source ("\\|") stays inside its cell.
    """
    text = line.strip()
    # Drop the outer separators.
    text = re.sub(r"^\s*[｜|]\s*", "", text)
    text = re.sub(r"\s*[｜|]\s*$", "", text)
    # Hide the escaped pipes, split, then put them back.
    marker = "\x00PIPE\x00"
    text = text.replace("\\|", marker)
    cells = re.split(r"[｜|]", text)
    return [c.replace(marker, "\\|").strip() for c in cells]


def _clean(text):
    """Strip markdown emphasis and surrounding whitespace."""
    text = (text or "").strip()
    # Remove bold/italic markers, including the ones the model leaves behind.
    text = re.sub(r"\*\*+", "", text)
    text = re.sub(r"(?<!\*)\*(?!\*)", "", text)
    text = re.sub(r"__+", "", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"^[-·•]\s*", "", text)
    return text.strip().strip("。 ").strip()


def _label_to_key(label):
    label = (label or "").strip()
    bare = label.strip("*·- _").strip()
    low = bare.lower()
    if low in LABELS:
        return LABELS[low]
    if bare in LABELS:
        return LABELS[bare]
    if low in ALIASES:
        return ALIASES[low]
    if bare in ALIASES:
        return ALIASES[bare]
    # "音效与配音（可选）" style labels.
    for known, key in list(LABELS.items()) + list(ALIASES.items()):
        if bare.startswith(known) or low.startswith(known):
            return key
    return None


def _extra_key(label, index, used=None):
    """The key of a column the script has but we do not know.

    A script may have columns of its own ("人物/旁白音色", for example).
    They are not thrown away: each one gets a key of its own, built from
    its name, so the column can be shown and edited like any other.

    The key is built from the name only, so it is the same every time the
    script is read.  That matters: the page sends the key back when a
    cell is edited, and the server has to find the column again.
    """
    bare = (label or "").strip().strip("*·- _").strip()
    if not bare:
        return None
    # A key that is safe to use in the page and in the file names.
    slug = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]+", "_", bare).strip("_").lower()
    if not slug:
        slug = "col%d" % index
    if used is None:
        return slug
    # Two columns may have the same name — add a number.
    if slug in used:
        n = 2
        while "%s_%d" % (slug, n) in used:
            n += 1
        slug = "%s_%d" % (slug, n)
    return slug


def _header_keys(header):
    """The keys of the columns of a table header.

    A column we know gets its usual key ("core", "dialogue", …); a column
    of the script gets a key of its own.  The result always has one key
    per cell, so the columns and the cells line up.
    """
    used = set()
    keys = []
    for i, cell in enumerate(header or []):
        key = _label_to_key(cell)
        if not key:
            key = _extra_key(cell, i, used)
        if key is None:
            keys.append(None)
            continue
        if key in used:
            # The same column twice: give the second one another key.
            n = 2
            while "%s_%d" % (key, n) in used:
                n += 1
            key = "%s_%d" % (key, n)
        used.add(key)
        keys.append(key)
    return keys


def script_columns(md):
    """The columns of the shot table in `md`, in the order they appear.

    The script decides which columns there are: whatever its table header
    says is what the shot list and the storyboard sheet show.  The
    columns the program needs ("编号", "时长", "对应页数") are always
    there, even when the script does not have them.

    Returns a list of (key, label) pairs.  The label is the name the
    script uses; the key is the name the program uses.
    """
    header = _shot_table_header(md)
    if not header:
        # No table in the script: the standard columns are used.
        return list(FIELDS)

    keys = _header_keys(header)
    cols = []
    seen = set()
    for i, label in enumerate(header):
        key = keys[i]
        label = (label or "").strip().strip("*·- _").strip()
        if not key:
            continue
        if key in seen:
            continue
        seen.add(key)
        cols.append((key, label or _default_label(key)))

    # Anything the script does not have is added at the end, so the
    # program still has what it needs.
    have = {k for k, _ in cols}
    for key, label in CORE_FIELDS:
        if key not in have:
            cols.append((key, label))
    return cols


def _default_label(key):
    """The usual name of a column, when the script did not name it."""
    for k, label in FIELDS:
        if k == key:
            return label
    return key


def _shot_table_header(md):
    """The header cells of the shot table in `md` (or None)."""
    lines = (md or "").split("\n")
    header = None
    for line in lines:
        if not _is_table_row(line):
            header = None
            continue
        if _is_table_sep(line):
            continue
        cells = _split_cells(line)
        if header is None:
            header = cells
            # Is this a shot table at all?  Two known columns are enough.
            known = sum(1 for c in cells if _label_to_key(c))
            if known < 2:
                header = None
            continue
        # The first data row: this is the shot table.
        return header
    return None


def _parse_table(md):
    """Parse a Markdown table into a list of shot dicts.

    Only tables whose header matches the known columns are used; other
    tables (a character list, a summary, …) are skipped.

    Columns are matched by their header name.  The positional fallback is
    only applied when the header is *exactly* our column order, so an extra
    column (e.g. "时长") never shifts everything sideways.

    Every shot also carries "_line": the 0-based index of its row in the
    source Markdown, so a row can later be removed from the script.
    """
    lines = md.split("\n")
    rows = []
    header = None
    header_keys = []
    for line_no, line in enumerate(lines):
        if not _is_table_row(line):
            header = None
            header_keys = []
            continue
        if _is_table_sep(line):
            continue
        cells = _split_cells(line)
        if header is None:
            header = cells
            # A column of the script that we do not know still gets a key
            # of its own, so nothing the script wrote is thrown away.
            header_keys = _header_keys(cells)
            # Decide whether this table is a shot table at all: two
            # columns we know are needed for that.
            known = sum(1 for c in cells if _label_to_key(c))
            if known < 2:
                header = None
                header_keys = []
            continue

        # Are the headers exactly our column order?  Then positional
        # matching is safe even for the columns we do not recognise.
        exact = (len(header_keys) == len(KEY_ORDER)
                 and header_keys == KEY_ORDER)

        shot = {}
        for i, cell in enumerate(cells):
            key = header_keys[i] if i < len(header_keys) else None
            if not key and exact and i < len(KEY_ORDER):
                key = KEY_ORDER[i]
            if key:
                shot[key] = _clean(cell)
        if shot:
            shot["_line"] = line_no
            rows.append(shot)
    return rows, header


def _apply_label(shot, label, value):
    """Store one labelled value in the shot, merging aliases."""
    key = _label_to_key(label)
    if not key:
        return False
    value = _clean(value)
    if not value:
        return True
    if key == "no" and shot.get("no"):
        # The heading already gave us the shot number ("## SHOT 01" plus
        # "- 编号: 01"): do not repeat it.
        return True
    if key in shot and shot[key]:
        # Keep both when two labels map to the same column.
        shot[key] = shot[key] + " / " + value
    else:
        shot[key] = value
    return True


def _parse_sections(md):
    """Parse headed sections into shot dicts."""
    shots = []
    current = None
    for raw in md.split("\n"):
        line = raw.rstrip()
        stripped = line.strip()

        # A heading starts a new shot.
        if stripped.startswith("#"):
            head = _SHOT_HEAD.match(stripped)
            if head:
                if current:
                    shots.append(current)
                current = {
                    "no": head.group(1),
                    "title": _clean(head.group(2)),
                }
                continue
            # A heading we do not understand still ends the previous shot.
            if current:
                shots.append(current)
                current = None
            continue

        if current is None:
            continue
        if not stripped:
            continue

        # Horizontal rules / separators end a shot.
        if re.fullmatch(r"[-=*_]{3,}", stripped):
            shots.append(current)
            current = None
            continue

        m = _LABEL_LINE.match(line)
        if m and _apply_label(current, m.group(1), m.group(2)):
            continue

        # A plain line right after the heading is the core description.
        if "core" not in current and not stripped.startswith(("|", ">")):
            current["core"] = _clean(stripped)

    if current:
        shots.append(current)
    return shots


def _parse_flat(md):
    """Parse a flat list of labelled lines (no headings at all)."""
    shots = []
    current = None
    for raw in md.split("\n"):
        line = raw.rstrip()
        if not line.strip():
            continue
        m = _LABEL_LINE.match(line)
        if m and _label_to_key(m.group(1)):
            key = _label_to_key(m.group(1))
            if key == "no":
                if current:
                    shots.append(current)
                current = {"no": _clean(m.group(2))}
                continue
            if current is None:
                current = {"no": str(len(shots) + 1)}
            _apply_label(current, m.group(1), m.group(2))
            continue
        if current is not None and "core" not in current:
            current["core"] = _clean(line)
    if current:
        shots.append(current)
    return shots


def parse_storyboard(md, columns=None):
    """Return a list of shot dicts with the keys of the script.

    Each dict always has every key of `columns` (missing ones are empty
    strings) plus a "title" key when the source had a heading.  When no
    columns are given, the columns of the script itself are used.
    """
    md = md or ""
    if columns is None:
        columns = script_columns(md)
    rows, _header = _parse_table(md)
    if not rows:
        rows = _parse_sections(md)
    if not rows:
        rows = _parse_flat(md)

    out = []
    for i, shot in enumerate(rows, 1):
        item = {key: (shot.get(key) or "").strip() for key, _label in columns}
        # A row whose cells are all empty is a blank row the user added:
        # leave its 编号 empty so it stays obviously unfinished.
        blank = not any(item.values())
        if not item.get("no") and not blank:
            item["no"] = str(i)
        if shot.get("_line") is not None:
            # Where this shot lives in the source Markdown, so a row can be
            # deleted from the script later.
            item["_line"] = shot["_line"]
        title = (shot.get("title") or "").strip()
        if title and not item.get("core"):
            # A heading usually carries the shot title; keep it as the core
            # description when nothing else filled that column.
            item["core"] = title

        # Older scripts (and hand-written ones) may still have separate
        # 景别 / 镜头设计 columns.  The sheet only has one 画面 column now,
        # so fold them back in instead of throwing the information away.
        size = (shot.get("shot_size") or "").strip()
        camera = (shot.get("camera") or "").strip()
        if size or camera:
            extra = "，".join(p for p in (size, camera) if p)
            if extra and extra not in item.get("core", ""):
                item["core"] = (item.get("core", "") + "（" + extra + "）").strip()
        out.append(item)
    return out


def normalize_rows(rows, columns=None):
    """Return shot rows with exactly the given column set.

    Older sheets had separate 景别 / 镜头设计 columns; those values are
    folded into the single 画面 column so no information is lost.

    `columns` is the list of (key, label) pairs the book uses — the ones
    the script brought with it.  When it is not given, the standard
    columns are used.
    """
    if columns is None:
        columns = list(FIELDS)
    out = []
    for i, row in enumerate(rows or [], 1):
        item = {key: str((row or {}).get(key, "") or "").strip()
                for key, _label in columns}
        if not item.get("no"):
            item["no"] = str(i)
        size = str((row or {}).get("shot_size", "") or "").strip()
        camera = str((row or {}).get("camera", "") or "").strip()
        if size or camera:
            extra = "，".join(p for p in (size, camera) if p)
            if extra and extra not in item.get("core", ""):
                item["core"] = (item.get("core", "") + "（" + extra + "）").strip()
        out.append(item)
    return out


def storyboard_to_markdown(rows, columns=None):
    """Render shot rows back to a Markdown table.

    The columns are the ones of the script, so the table that is written
    back has the same header it had before.
    """
    if not rows:
        return ""
    if columns is None:
        columns = list(FIELDS)
    header = "| " + " | ".join(label for _key, label in columns) + " |"
    sep = "| " + " | ".join("---" for _ in columns) + " |"
    lines = [header, sep]
    for row in rows:
        cells = [str(row.get(key, "") or "").replace("|", "\\|").replace("\n", " ")
                 for key, _label in columns]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def shot_prompt_markdown(row, index=1):
    """The prompt of one shot, as a Markdown block.

    This is the "分镜提示词" of the video step: the text of the shot is
    turned into a block of Markdown, so it can be dropped into the
    general prompt and handed to the video model as it is.
    """
    row = row or {}
    no = str(row.get("no") or index).strip()
    lines = [f"### 第 {no} 镜"]

    duration = str(row.get("duration") or "").strip()
    if duration:
        lines.append(f"- **时长**：{duration}")

    core = str(row.get("core") or "").strip()
    if core:
        lines.append(f"- **画面**：{core}")

    action = str(row.get("action") or "").strip()
    if action:
        lines.append(f"- **动作与运镜**：{action}")

    dialogue = str(row.get("dialogue") or "").strip()
    if dialogue:
        lines.append(f"- **对白台词**：{dialogue}")

    narration = str(row.get("narration") or "").strip()
    if narration:
        lines.append(f"- **旁白**：{narration}")

    audio = str(row.get("audio") or "").strip()
    if audio:
        lines.append(f"- **音效与配音**：{audio}")

    emotion = str(row.get("emotion") or "").strip()
    if emotion:
        lines.append(f"- **人物情绪**：{emotion}")

    note = str(row.get("note") or "").strip()
    if note:
        lines.append(f"- **备注**：{note}")

    page = str(row.get("page") or "").strip()
    if page:
        lines.append(f"- **对应页数**：{page}")

    return "\n".join(lines)


def shot_prompts_markdown(rows):
    """The prompts of all the shots, as one Markdown document."""
    blocks = []
    for i, row in enumerate(rows or [], 1):
        blocks.append(shot_prompt_markdown(row, i))
    return "\n\n".join(blocks)


def build_video_prompt(general, shot_md):
    """The full video prompt: the general part plus the shot part."""
    general = (general or "").strip()
    shot_md = (shot_md or "").strip()
    if general and shot_md:
        return f"{general}\n\n{shot_md}"
    return general or shot_md


def replace_shot_table(md, rows, columns=None):
    """Replace the shot table in `md` with `rows`.

    Used to write the storyboard sheet back into the script, so an edit made
    in section 5 really shows up in the script (and in section 3).
    Everything outside the table (headings, notes, lists) is kept.

    The columns of the table that is written back are the ones the script
    already had, so the header keeps its own names and its own order.

    Returns the new Markdown, or the original when there is no shot table
    to replace.
    """
    md = md or ""
    rows = rows or []
    if not rows:
        return md
    if columns is None:
        columns = script_columns(md)

    lines = md.split("\n")
    mapping = _table_column_indexes(md)
    if not mapping:
        return md

    # Find the header line of the shot table and where its rows end.
    header_line = None
    for i, line in enumerate(lines):
        if not _is_table_row(line) or _is_table_sep(line):
            continue
        cells = _split_cells(line)
        keys = [_label_to_key(c) for c in cells]
        if sum(1 for k in keys if k) >= 2:
            header_line = i
            break
    if header_line is None:
        return md

    # The table runs from the header until the first non-row line.
    end = header_line + 1
    while end < len(lines) and _is_table_row(lines[end]):
        end += 1

    new_table = storyboard_to_markdown(rows, columns).split("\n")
    out = lines[:header_line] + new_table + lines[end:]
    return "\n".join(out)


def delete_shot_rows(md, indexes):
    """Remove the given shot rows from the source Markdown.

    `indexes` holds the `_line` values recorded by the parser.  Lines that
    are not table rows (the heading, the blank lines around them, the
    summary paragraphs) are kept, so the script still reads well.

    Returns the new Markdown and how many lines were removed.
    """
    md = md or ""
    targets = {int(i) for i in (indexes or [])}
    if not targets:
        return md, 0

    lines = md.split("\n")
    kept = []
    removed = 0
    for i, line in enumerate(lines):
        if i in targets and _is_table_row(line) \
                and not _is_table_sep(line):
            removed += 1
            continue
        kept.append(line)
    return "\n".join(kept), removed


def _table_column_indexes(md):
    """Return {field key: column index} for the first shot table in `md`.

    Only the header of the table that actually holds the shots is used, so
    an unrelated table earlier in the document cannot shift the columns.
    """
    lines = md.split("\n")
    header = None
    header_keys = []
    for line in lines:
        if not _is_table_row(line):
            header = None
            header_keys = []
            continue
        if _is_table_sep(line):
            continue
        cells = _split_cells(line)
        if header is None:
            header = cells
            header_keys = _header_keys(cells)
            if sum(1 for c in cells if _label_to_key(c)) < 2:
                header = None
                header_keys = []
            continue
        # This is the first data row of a shot table: build the map.
        mapping = {}
        for i, key in enumerate(header_keys):
            if key:
                mapping[key] = i
        if len(header_keys) == len(KEY_ORDER) and header_keys == KEY_ORDER:
            for i, key in enumerate(KEY_ORDER):
                mapping.setdefault(key, i)
        return mapping
    return {}


def update_shot_cell(md, line_no, key, value):
    """Set one cell of one shot row in the source Markdown.

    `line_no` is the row's line number in the Markdown (as recorded by the
    parser) and `key` is the field name ("core", "dialogue", ...).
    Returns the new Markdown and whether anything changed.
    """
    md = md or ""
    if line_no is None:
        return md, False
    lines = md.split("\n")
    idx = int(line_no)
    if idx < 0 or idx >= len(lines):
        return md, False
    if not _is_table_row(lines[idx]):
        return md, False

    mapping = _table_column_indexes(md)
    col = mapping.get(key)
    if col is None:
        return md, False

    cells = _split_cells(lines[idx])
    while len(cells) <= col:
        cells.append(" ")
    cells[col] = " " + str(value or "").replace("|", "\\|").replace("\n", " ").strip() + " "
    lines[idx] = "| " + " | ".join(c.strip() for c in cells) + " |"
    return "\n".join(lines), True


def add_blank_shot_row(md, after_line=None):
    """Append an empty shot row to the shot table in the Markdown.

    The new row is added at the end of the table, so the script still reads
    top to bottom.  Returns the new Markdown and the line number of the
    added row.
    """
    md = md or ""
    lines = md.split("\n")

    # Find the shot table: its header, and the last data row inside it.
    header_idx = None
    header_keys = []
    last_row_idx = None
    for i, line in enumerate(lines):
        if not _is_table_row(line):
            # A non-table line.  Before we have found the table we simply
            # skip it; afterwards the table has ended.
            if header_idx is not None:
                break
            continue
        if _is_table_sep(line):
            continue
        cells = _split_cells(line)
        if header_idx is None:
            header_keys = [_label_to_key(c) for c in cells]
            if sum(1 for k in header_keys if k) < 2:
                header_idx = None
                header_keys = []
                continue
            header_idx = i
            continue
        last_row_idx = i

    if header_idx is None:
        # No table yet: build one with the canonical columns.
        table = storyboard_to_markdown([{k: "" for k, _ in FIELDS}])
        base = md.rstrip().split("\n")
        new_md = "\n".join(base) + "\n\n" + table + "\n"
        return new_md, len(base) + 2

    ncols = len(_split_cells(lines[header_idx]))
    blank = "| " + " | ".join([""] * ncols) + " |"

    insert_at = (last_row_idx + 1) if last_row_idx is not None else header_idx + 2
    lines.insert(insert_at, blank)
    return "\n".join(lines), insert_at
