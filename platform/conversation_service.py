"""The conversation log of a book (对话记录).

Every book (绘本) can have a running log of what was discussed and done
while it was being made: the prompts that were tried, the videos that
were generated, the notes about the story.  The log lives in the
metadata store (see db.py), so several processes can write to it at the
same time without losing each other's entries.

Each conversation is one document:

    {
        "id": "c_ab12cd34ef",
        "project_id": "p_e2af374802",
        "title": "第一集 · 雪地巴士",
        "created_at": "2026-11-24 12:50:00",
        "updated_at": "2026-11-24 12:55:00",
        "messages": [
            {"role": "user", "text": "…", "at": "2026-11-24 12:50:00"},
            {"role": "assistant", "text": "…", "at": "2026-11-24 12:50:12",
             "kind": "video", "ref": "video_353cc60f.mp4"},
        ],
    }
"""

import threading
import time
import uuid

from . import db

_lock = threading.RLock()

# How many messages one conversation keeps.  Older entries are dropped
# from the front, so a long session cannot grow the document without end.
MAX_MESSAGES = 500


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _new_id():
    return f"c_{uuid.uuid4().hex[:10]}"


def _key(project_id, conversation_id):
    """The document key of one conversation."""
    return f"{project_id}:{conversation_id}"


def _read_all(project_id):
    """Every conversation of one book, newest first."""
    prefix = f"{project_id}:"
    out = []
    for kind in _iter_documents(db.NS_CONVERSATIONS, prefix):
        conv = db.get(db.NS_CONVERSATIONS, kind)
        if isinstance(conv, dict):
            conv.setdefault("messages", [])
            out.append(conv)
    out.sort(key=lambda c: c.get("updated_at", ""), reverse=True)
    return out


def _iter_documents(namespace, prefix):
    """The keys of the documents that start with `prefix`.

    The metadata store keeps one document per key, and there is no way to
    list keys, so the conversation ids are kept in one index document.
    """
    index = db.get(namespace, f"{prefix}__index", []) or []
    return [f"{prefix}{cid}" for cid in index]


def _read_index(project_id):
    """The list of conversation ids of one book, oldest first."""
    return list(db.get(db.NS_CONVERSATIONS, f"{project_id}:__index", []) or [])


def _write_index(project_id, ids):
    db.put(db.NS_CONVERSATIONS, f"{project_id}:__index", list(ids))


def _touch(project_id, conversation):
    """Store the conversation and refresh its place in the index."""
    with _lock:
        ids = _read_index(project_id)
        cid = conversation["id"]
        if cid not in ids:
            ids.append(cid)
        db.put(db.NS_CONVERSATIONS, _key(project_id, cid), conversation)
        _write_index(project_id, ids)
    return conversation


def _migrate_orphan():
    """Nothing to migrate: conversations are new.  Kept for symmetry."""
    return None


# --------------------------------------------------------------------------
# Conversations
# --------------------------------------------------------------------------

def list_conversations(project_id):
    """The conversations of one book, newest first."""
    if not project_id:
        return []
    return _read_all(project_id)


def get_conversation(project_id, conversation_id):
    """One conversation, or None."""
    conv = db.get(db.NS_CONVERSATIONS, _key(project_id, conversation_id))
    if not isinstance(conv, dict):
        return None
    conv.setdefault("messages", [])
    return conv


def create_conversation(project_id, title=None, role=None):
    """Start a new conversation for one book."""
    title = (title or "").strip() or "新的对话"
    conv = {
        "id": _new_id(),
        "project_id": project_id,
        "title": title,
        "created_at": _now(),
        "updated_at": _now(),
        "messages": [],
    }
    if role:
        conv["created_by"] = role
    return _touch(project_id, conv)


def rename_conversation(project_id, conversation_id, title):
    """Give a conversation another name."""
    conv = get_conversation(project_id, conversation_id)
    if not conv:
        return None
    conv["title"] = (title or "").strip() or conv.get("title", "新的对话")
    conv["updated_at"] = _now()
    return _touch(project_id, conv)


def append_message(project_id, conversation_id, role, text, kind=None, ref=None):
    """Add one entry to a conversation.

    The read and the write happen in one atomic step, so two people
    writing at the same time cannot lose each other's messages.
    """
    text = (text or "").strip()
    if not text and not kind:
        return None

    def mutate(current):
        conv = dict(current) if isinstance(current, dict) else {}
        conv.setdefault("messages", [])
        entry = {"role": role or "user", "text": text, "at": _now()}
        if kind:
            entry["kind"] = kind
        if ref:
            entry["ref"] = ref
        conv["messages"].append(entry)
        # Keep the document from growing without end.
        if len(conv["messages"]) > MAX_MESSAGES:
            conv["messages"] = conv["messages"][-MAX_MESSAGES:]
        conv["updated_at"] = _now()
        return conv

    new = db.update(db.NS_CONVERSATIONS, _key(project_id, conversation_id),
                    mutate, default=None)
    if new is None:
        # The conversation does not exist yet; make it and try again.
        create_conversation(project_id, title=conversation_id)
        new = db.update(db.NS_CONVERSATIONS, _key(project_id, conversation_id),
                        mutate, default=None)
    return new


def delete_conversation(project_id, conversation_id):
    """Remove a conversation.  Returns True when something was removed."""
    with _lock:
        conv = get_conversation(project_id, conversation_id)
        if not conv:
            return False
        ids = [cid for cid in _read_index(project_id) if cid != conversation_id]
        _write_index(project_id, ids)
        db.delete(db.NS_CONVERSATIONS, _key(project_id, conversation_id))
        return True


def clear_messages(project_id, conversation_id):
    """Throw the messages of a conversation away, keep the conversation."""
    conv = get_conversation(project_id, conversation_id)
    if not conv:
        return None
    conv["messages"] = []
    conv["updated_at"] = _now()
    return _touch(project_id, conv)
