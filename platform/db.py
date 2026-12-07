"""The metadata store.

Every piece of metadata (the books, the accounts, the script versions,
the saved prompts, the image and video records) used to live in a JSON
file that was rewritten in full on every save.  That is not safe when
more than one process writes at the same time: two workers of the same
server would overwrite each other, and a crash in the middle would leave
a half-written file behind.

This module keeps the same data in a real database, so several processes
can work on it at the same time:

  * PostgreSQL when DATABASE_URL is set  (the production setup)
  * SQLite otherwise                      (the local setup; it needs no
                                           server and is safe across
                                           processes in WAL mode)

The data itself does not change: every store is a set of named JSON
documents, so the shape stays exactly what it was before.  That makes it
possible to move the existing files over without changing anything else.

The big files (PDF pages, generated pictures, videos) are *not* stored
here — they stay on disk or in the object storage.  This store only keeps
the small records that point at them.
"""

import json
import os
import sqlite3
import threading
import time

from . import config

# The namespaces of the documents.  Each one is what used to be a file.
NS_PROJECTS = "projects"
NS_SESSIONS = "sessions"
NS_SHARES = "shares"
NS_USERS = "users"
NS_SECRET = "secret"
NS_SCRIPT_VERSIONS = "script_versions"
NS_SAVED_PROMPTS = "saved_prompts"
NS_GENERATED_META = "generated_meta"
NS_VIDEO_META = "video_meta"
NS_CONVERSATIONS = "conversations"

# How long a SQLite connection waits for a lock before it gives up.
SQLITE_BUSY_TIMEOUT = 15.0

_lock = threading.RLock()
_backend = None          # "postgres" | "sqlite" | "files"
_conn_pool = None
_pool_lock = threading.Lock()
_initialised = False


# --------------------------------------------------------------------------
# Which backend
# --------------------------------------------------------------------------

def database_url():
    """The database to use, from the environment (or the .env file)."""
    return (config.ENV.get("DATABASE_URL")
            or os.environ.get("DATABASE_URL") or "").strip()


def sqlite_path():
    """Where the SQLite file lives.

    The path can be given in the usual form "sqlite:///var/lib/huiben/hub.db"
    or as a plain path.
    """
    url = database_url()
    if url.startswith("sqlite:///"):
        # "sqlite:///var/lib/x.db" -> "/var/lib/x.db"
        path = url[len("sqlite:///"):]
        if path:
            return path
    custom = (config.ENV.get("SQLITE_PATH")
              or os.environ.get("SQLITE_PATH") or "").strip()
    if custom:
        return custom
    return os.path.join(config.DATA_DIR, "hub.db")


def backend():
    """Which backend is in use: postgres, sqlite or files."""
    global _backend
    if _backend:
        return _backend
    url = database_url()
    if url.startswith("postgres://") or url.startswith("postgresql://"):
        _backend = "postgres"
    elif url == "files":
        _backend = "files"
    else:
        _backend = "sqlite"
    return _backend


# --------------------------------------------------------------------------
# The schema
# --------------------------------------------------------------------------

# One table for every backend.  The name and the columns are the same, so
# the two backends hold exactly the same data.
_CREATE_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    namespace  TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (namespace, key)
)
"""

_CREATE_SQLITE = _CREATE_SQL
_CREATE_POSTGRES = _CREATE_SQL.replace("REAL", "DOUBLE PRECISION")


def init():
    """Make sure the database is there and the tables exist."""
    global _initialised
    with _lock:
        if _initialised:
            return backend()
        kind = backend()
        if kind == "files":
            _initialised = True
            return kind
        if kind == "sqlite":
            path = sqlite_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            conn = _sqlite_connect(path)
            conn.execute(_CREATE_SQLITE)
            conn.commit()
            conn.close()
        else:
            conn = _postgres_connect()
            with conn:
                with conn.cursor() as cur:
                    cur.execute(_CREATE_POSTGRES)
            conn.close()
        _initialised = True
        return kind


def _sqlite_connect(path=None):
    """A SQLite connection that is safe to use from several processes.

    WAL mode lets readers work while a writer is busy, and the busy
    timeout makes a writer wait instead of failing right away.
    """
    path = path or sqlite_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=SQLITE_BUSY_TIMEOUT,
                           isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={int(SQLITE_BUSY_TIMEOUT * 1000)}")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _postgres_connect():
    """A PostgreSQL connection."""
    import psycopg2  # imported late: only needed with a database
    return psycopg2.connect(database_url())


# --------------------------------------------------------------------------
# Reading and writing
# --------------------------------------------------------------------------

def get(namespace, key, default=None):
    """Return the document under (namespace, key), or the default."""
    kind = init()
    if kind == "files":
        return _files_get(namespace, key, default)
    if kind == "sqlite":
        conn = _sqlite_connect()
        try:
            row = conn.execute(
                "SELECT value FROM documents WHERE namespace = ? AND key = ?",
                (namespace, str(key)),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return default
        return _decode(row[0], default)
    conn = _postgres_connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT value FROM documents "
                    "WHERE namespace = %s AND key = %s",
                    (namespace, str(key)),
                )
                row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return default
    return _decode(row[0], default)


def put(namespace, key, value):
    """Store a document under (namespace, key)."""
    kind = init()
    payload = json.dumps(value, ensure_ascii=False)
    stamp = time.time()
    if kind == "files":
        return _files_put(namespace, key, value)
    if kind == "sqlite":
        conn = _sqlite_connect()
        try:
            conn.execute(
                "INSERT INTO documents (namespace, key, value, updated_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(namespace, key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (namespace, str(key), payload, stamp),
            )
        finally:
            conn.close()
        return value
    conn = _postgres_connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO documents (namespace, key, value, updated_at) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT(namespace, key) DO UPDATE SET "
                    "value = EXCLUDED.value, updated_at = EXCLUDED.updated_at",
                    (namespace, str(key), payload, stamp),
                )
    finally:
        conn.close()
    return value


def update(namespace, key, mutate, default=None):
    """Change a document in one atomic step.

    `mutate` receives the current value and returns the new one.  The
    read and the write happen inside one transaction, so two processes
    working on the same document cannot lose each other's changes the
    way "read, change in Python, write back" would.

    Returns the new value.
    """
    kind = init()
    if kind == "files":
        with _FileLock():
            data = _files_read(namespace)
            current = data.get(str(key), default)
            new_value = mutate(current)
            data[str(key)] = new_value
            _files_write(namespace, data)
            return new_value

    if kind == "sqlite":
        conn = _sqlite_connect()
        try:
            # IMMEDIATE takes the write lock right away, so the read
            # below cannot be invalidated by another writer.
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT value FROM documents "
                    "WHERE namespace = ? AND key = ?",
                    (namespace, str(key)),
                ).fetchone()
                current = _decode(row[0], default) if row else default
                new_value = mutate(current)
                conn.execute(
                    "INSERT INTO documents (namespace, key, value, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(namespace, key) DO UPDATE SET "
                    "value = excluded.value, updated_at = excluded.updated_at",
                    (namespace, str(key),
                     json.dumps(new_value, ensure_ascii=False), time.time()),
                )
                conn.execute("COMMIT")
                return new_value
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    conn = _postgres_connect()
    try:
        with conn:
            with conn.cursor() as cur:
                # FOR UPDATE locks the row until the transaction ends.
                cur.execute(
                    "SELECT value FROM documents "
                    "WHERE namespace = %s AND key = %s FOR UPDATE",
                    (namespace, str(key)),
                )
                row = cur.fetchone()
                current = _decode(row[0], default) if row else default
                new_value = mutate(current)
                cur.execute(
                    "INSERT INTO documents (namespace, key, value, updated_at) "
                    "VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT(namespace, key) DO UPDATE SET "
                    "value = EXCLUDED.value, updated_at = EXCLUDED.updated_at",
                    (namespace, str(key),
                     json.dumps(new_value, ensure_ascii=False), time.time()),
                )
        return new_value
    finally:
        conn.close()


def delete(namespace, key):
    """Remove a document.  Returns True when something was removed."""
    kind = init()
    if kind == "files":
        return _files_delete(namespace, key)
    if kind == "sqlite":
        conn = _sqlite_connect()
        try:
            cur = conn.execute(
                "DELETE FROM documents WHERE namespace = ? AND key = ?",
                (namespace, str(key)),
            )
            removed = cur.rowcount > 0
        finally:
            conn.close()
        return removed
    conn = _postgres_connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM documents WHERE namespace = %s AND key = %s",
                    (namespace, str(key)),
                )
                removed = cur.rowcount > 0
    finally:
        conn.close()
    return removed


def keys(namespace):
    """Every key of a namespace."""
    kind = init()
    if kind == "files":
        return _files_keys(namespace)
    if kind == "sqlite":
        conn = _sqlite_connect()
        try:
            rows = conn.execute(
                "SELECT key FROM documents WHERE namespace = ?", (namespace,)
            ).fetchall()
        finally:
            conn.close()
        return [r[0] for r in rows]
    conn = _postgres_connect()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT key FROM documents WHERE namespace = %s", (namespace,)
                )
                rows = cur.fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _decode(raw, default):
    try:
        return json.loads(raw)
    except Exception:
        return default


# --------------------------------------------------------------------------
# The old JSON files (the "files" backend)
#
# This is only used when DATABASE_URL says so.  It keeps the old layout,
# but with a file lock, so several processes do not overwrite each other
# any more either.
# --------------------------------------------------------------------------

def _lock_path():
    return os.path.join(config.DATA_DIR, "store.lock")


class _FileLock:
    """A lock that works between processes, not only inside one."""

    def __init__(self):
        self._fh = None
        self._depth = 0

    def __enter__(self):
        if self._depth == 0:
            try:
                import fcntl
                os.makedirs(config.DATA_DIR, exist_ok=True)
                self._fh = open(_lock_path(), "a+")
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
            except Exception:
                self._fh = None
        self._depth += 1
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        if self._depth == 0 and self._fh is not None:
            try:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        return False


def _files_file(namespace):
    """The JSON file that holds one namespace."""
    return os.path.join(config.DATA_DIR, f"{namespace}.json")


def _files_read(namespace):
    path = _files_file(namespace)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _files_write(namespace, data):
    path = _files_file(namespace)
    os.makedirs(config.DATA_DIR, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _files_get(namespace, key, default):
    with _FileLock():
        return _files_read(namespace).get(str(key), default)


def _files_put(namespace, key, value):
    with _FileLock():
        data = _files_read(namespace)
        data[str(key)] = value
        _files_write(namespace, data)
    return value


def _files_delete(namespace, key):
    with _FileLock():
        data = _files_read(namespace)
        if str(key) in data:
            del data[str(key)]
            _files_write(namespace, data)
            return True
    return False


def _files_keys(namespace):
    with _FileLock():
        return list(_files_read(namespace).keys())
