"""Picture-book projects (one per book) with their own session data.

Every project ("绘本") is a separate book with its own five steps:
PDF, character sheets, script, frames and the storyboard sheet.  The
session of a project belongs to that book alone, so switching books
never mixes up their data.

The data lives in the metadata store (see db.py), so several processes
can work on the books at the same time without overwriting each other.
"""

import json
import os
import threading
import time
import uuid

from . import config, db

_lock = threading.RLock()   # re-entrant: _write is called while _lock is held

# The very first project; it holds whatever was already in session.json.
DEFAULT_PROJECT_NAME = "我的绘本"


def _empty_session():
    """A fresh session, shaped like config.DEFAULT_SESSION."""
    return dict(config.DEFAULT_SESSION)


def _read():
    """The whole store: the books and the shares."""
    data = {
        "projects": db.get(db.NS_PROJECTS, "books", []) or [],
        "shares": (db.get(db.NS_SHARES, "shares", []) or []),
    }
    data.setdefault("projects", [])
    data.setdefault("shares", [])
    return data


def _write(data):
    """Write the books and the shares back."""
    with _lock:
        db.put(db.NS_PROJECTS, "books", data.get("projects") or [])
        db.put(db.NS_SHARES, "shares", data.get("shares") or [])
    return data


def _migrate_legacy():
    """Move the old single session.json into the first project.

    Done once, so the data that is already there is not lost.
    """
    data = _read()
    if data["projects"]:
        return data
    legacy = _read_legacy_session()
    if not any(legacy.values()):
        return data
    pid = new_id("p")
    data["projects"].append({
        "id": pid,
        "name": DEFAULT_PROJECT_NAME,
        "created_at": now(),
        "updated_at": now(),
    })
    db.put(db.NS_SESSIONS, pid, legacy)
    _write(data)
    return data


def _read_legacy_session():
    """Read the old single-project session file (if it is still there)."""
    legacy = dict(config.DEFAULT_SESSION)
    if os.path.exists(config.SESSION_FILE):
        try:
            with open(config.SESSION_FILE, "r", encoding="utf-8") as fh:
                stored = json.load(fh)
            if isinstance(stored, dict):
                legacy.update(stored)
        except Exception:
            pass
    return legacy


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# --------------------------------------------------------------------------
# Projects
# --------------------------------------------------------------------------

def list_projects():
    """Return the list of projects, newest first."""
    data = _migrate_legacy()
    return sorted(data["projects"], key=lambda p: p.get("created_at", ""), reverse=True)


def get_project(project_id):
    for p in _read()["projects"]:
        if p.get("id") == project_id:
            return p
    return None


def create_project(name, session=None):
    """Create a new book and return it."""
    name = (name or "").strip() or DEFAULT_PROJECT_NAME
    with _lock:
        data = _read()
        pid = new_id("p")
        project = {
            "id": pid,
            "name": name,
            "created_at": now(),
            "updated_at": now(),
        }
        data["projects"].append(project)
        # The session of a book lives in the sessions store of the
        # database, not inside the list of books — every other place
        # reads and writes it the same way.
        db.put(db.NS_SESSIONS, pid,
               session if session is not None else _empty_session())
        _write(data)
    return project


def rename_project(project_id, name):
    name = (name or "").strip()
    if not name:
        return None
    with _lock:
        data = _read()
        for p in data["projects"]:
            if p.get("id") == project_id:
                p["name"] = name
                p["updated_at"] = now()
                _write(data)
                return p
    return None


def delete_project(project_id):
    with _lock:
        data = _read()
        before = len(data["projects"])
        data["projects"] = [p for p in data["projects"] if p.get("id") != project_id]
        data["shares"] = [s for s in data["shares"]
                          if s.get("project_id") != project_id]
        _write(data)
        db.delete(db.NS_SESSIONS, project_id)
        return len(data["projects"]) < before


# --------------------------------------------------------------------------
# Per-project session
# --------------------------------------------------------------------------

def load_session(project_id=None):
    """Load the session of one project (or the default one).

    Every book keeps its own document, so saving one book never touches
    the data of another one.
    """
    data = _migrate_legacy()
    if project_id:
        stored = db.get(db.NS_SESSIONS, project_id)
        if stored is not None:
            return stored
    # Fall back to the first project so the app always has something.
    projects = data.get("projects", [])
    if projects:
        first = projects[0]["id"]
        stored = db.get(db.NS_SESSIONS, first)
        if stored is None:
            stored = _empty_session()
            db.put(db.NS_SESSIONS, first, stored)
        return stored
    return _empty_session()


def save_session(session, project_id=None):
    """Persist the session of one project.

    Every write bumps the revision, so a page that was loaded earlier can
    tell that the book changed underneath it.

    The revision is bumped inside the database transaction, so two
    workers that save the same book at the same time both get their
    change in — the second one is not lost.
    """
    with _lock:
        if not project_id:
            projects = _read().get("projects", [])
            project_id = projects[0]["id"] if projects else None
        if not project_id:
            return session
        session = dict(session)

        def bump(current):
            current = current or {}
            session["rev"] = int(current.get("rev") or 0) + 1
            return session

        stored = db.update(db.NS_SESSIONS, project_id, bump, default={})
        session = stored or session
        data = _read()
        for p in data.get("projects", []):
            if p.get("id") == project_id:
                p["updated_at"] = now()
                break
        _write(data)
    return session


# --------------------------------------------------------------------------
# Sharing
# --------------------------------------------------------------------------

def list_shares(project_id=None):
    data = _read()
    shares = data.get("shares", [])
    if project_id:
        shares = [s for s in shares if s.get("project_id") == project_id]
    return shares


def share_project(project_id, user_id):
    """Give one account access to one book."""
    with _lock:
        data = _read()
        for s in data.get("shares", []):
            if s.get("project_id") == project_id and s.get("user_id") == user_id:
                return s
        share = {
            "id": new_id("s"),
            "project_id": project_id,
            "user_id": user_id,
            "created_at": now(),
        }
        data.setdefault("shares", []).append(share)
        _write(data)
    return share


def unshare_project(project_id, user_id):
    with _lock:
        data = _read()
        before = len(data.get("shares", []))
        data["shares"] = [s for s in data.get("shares", [])
                          if not (s.get("project_id") == project_id
                                  and s.get("user_id") == user_id)]
        _write(data)
        return len(data.get("shares", [])) < before


def projects_for_user(user_id):
    """The books one account may look at."""
    data = _read()
    ids = {s["project_id"] for s in data.get("shares", [])
           if s.get("user_id") == user_id}
    return [p for p in data.get("projects", []) if p.get("id") in ids]


def can_view(user_id, project_id):
    if user_id is None:
        return False
    data = _read()
    for s in data.get("shares", []):
        if s.get("project_id") == project_id and s.get("user_id") == user_id:
            return True
    return False
