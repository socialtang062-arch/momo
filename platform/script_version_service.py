"""Saved versions of the storyboard script.

The user can save the current script as a version, drop single rows from
a saved version, and then confirm a version so the storyboard sheet is
built from that exact text.

Every book keeps its own versions: the file holds one entry per book, so
a script saved in one picture book never shows up in another one.
"""

import json
import os
import threading
import time

from . import config, db

VERSIONS_FILE = os.path.join(config.DATA_DIR, "script_versions.json")
_lock = threading.RLock()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_all():
    """Read the whole store: {book_id: [version, ...]}."""
    return db.get(db.NS_SCRIPT_VERSIONS, "all", {}) or {}


def _write_all(books):
    with _lock:
        db.put(db.NS_SCRIPT_VERSIONS, "all", books)
    return books


def _key(project_id):
    return str(project_id or "")


def load_versions(project_id=None):
    """Return the saved versions of one book (newest first)."""
    books = _read_all()
    items = books.get(_key(project_id)) or []
    return items if isinstance(items, list) else []


def save_versions(items, project_id=None):
    """Replace the versions of one book."""
    with _lock:
        books = _read_all()
        books[_key(project_id)] = list(items or [])
        _write_all(books)
    return items


def list_versions(project_id=None):
    """Return the saved versions without their (large) script text."""
    out = []
    for v in load_versions(project_id):
        text = v.get("script") or ""
        out.append({
            "id": v.get("id"),
            "name": v.get("name") or "",
            "created": v.get("created") or "",
            "updated": v.get("updated") or "",
            "confirmed": bool(v.get("confirmed")),
            "shots": v.get("shots", 0),
            "chars": len(text),
        })
    return out


def get_version(version_id, project_id=None):
    for v in load_versions(project_id):
        if v.get("id") == version_id:
            return v
    return None


def save_version(script, name="", shots=0, version_id=None, project_id=None):
    """Save the script as a version (or update an existing one)."""
    items = load_versions(project_id)
    script = script or ""
    now = _now()

    if version_id:
        for v in items:
            if v.get("id") == version_id:
                v["script"] = script
                v["name"] = name or v.get("name") or ""
                v["updated"] = now
                v["shots"] = shots
                save_versions(items, project_id)
                return v

    item = {
        "id": f"v{int(time.time() * 1000):x}",
        "name": name or f"脚本 {now}",
        "script": script,
        "created": now,
        "updated": now,
        "confirmed": False,
        "shots": shots,
    }
    items.insert(0, item)
    save_versions(items, project_id)
    return item


def update_script(version_id, script, shots=None, project_id=None):
    """Replace the text of a saved version."""
    items = load_versions(project_id)
    for v in items:
        if v.get("id") == version_id:
            v["script"] = script or ""
            v["updated"] = _now()
            if shots is not None:
                v["shots"] = shots
            save_versions(items, project_id)
            return v
    return None


def rename_version(version_id, name, project_id=None):
    items = load_versions(project_id)
    for v in items:
        if v.get("id") == version_id:
            v["name"] = name or ""
            v["updated"] = _now()
            save_versions(items, project_id)
            return v
    return None


def delete_version(version_id, project_id=None):
    items = load_versions(project_id)
    kept = [v for v in items if v.get("id") != version_id]
    save_versions(kept, project_id)
    return len(kept)


def confirm_version(version_id, project_id=None):
    """Mark a version as the one the storyboard sheet must use."""
    items = load_versions(project_id)
    target = None
    for v in items:
        v["confirmed"] = False
        if v.get("id") == version_id:
            target = v
    if target is None:
        return None
    target["confirmed"] = True
    target["updated"] = _now()
    save_versions(items, project_id)
    return target


def confirmed_version(project_id=None):
    """Return the confirmed version of this book (or None)."""
    for v in load_versions(project_id):
        if v.get("confirmed"):
            return v
    return None
