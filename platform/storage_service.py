"""Where the big files live: on the disk or in the object storage.

The pictures and the videos of a book are the bulky part of this
platform — a few hundred megabytes per book.  On the server that does
not fit on the small system disk, so the files can be put in Tencent
Cloud COS (or any other S3-like service) instead.

How it works:

  * The metadata (the database) always keeps the *name* of every file.
  * A file is written to the local disk first, and then sent to COS.
  * When it is read, it comes from COS; the local copy is only a cache.
  * The browser always gets a normal URL (/files/...), so the pages do
    not have to know where the file really is.

Set these in the .env file to turn it on:

    COS_SECRET_ID=...
    COS_SECRET_KEY=...
    COS_REGION=ap-guangzhou
    COS_BUCKET=my-bucket-1250000000
    COS_PUBLIC_URL=https://my-bucket-1250000000.cos.ap-guangzhou.myqcloud.com

Without them everything stays on the local disk, exactly as before.
"""

import hashlib
import mimetypes
import os
import posixpath
import shutil
import threading
import time

from . import config

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

_cos_client = None
_cos_lock = threading.Lock()
_uploaded = set()      # the files already sent to COS
_upload_lock = threading.Lock()

# The answer to "is this file in the object storage?", remembered for
# a while (key -> (when, found)).  It keeps the picture pages from
# asking the object storage about every single file.
_exists_cache = {}
_exists_lock = threading.Lock()
_EXISTS_TTL = 60      # seconds


def cos_enabled():
    """True when the files should go to the object storage."""
    return bool(cos_secret_id() and cos_secret_key() and cos_bucket())


def cos_secret_id():
    return (config.ENV.get("COS_SECRET_ID") or "").strip()


def cos_secret_key():
    return (config.ENV.get("COS_SECRET_KEY") or "").strip()


def cos_region():
    return (config.ENV.get("COS_REGION") or "ap-guangzhou").strip()


def cos_bucket():
    return (config.ENV.get("COS_BUCKET") or "").strip()


def cos_public_url():
    """The address the files are served from."""
    custom = (config.ENV.get("COS_PUBLIC_URL") or "").strip()
    if custom:
        return custom.rstrip("/")
    if cos_bucket():
        return (f"https://{cos_bucket()}.cos.{cos_region()}.myqcloud.com")
    return ""


def _get_client():
    """The COS client, made once."""
    global _cos_client
    with _cos_lock:
        if _cos_client is not None:
            return _cos_client
        try:
            from qcloud_cos import CosConfig, CosS3Client
        except ImportError:
            return None
        try:
            cfg = CosConfig(Region=cos_region(),
                            SecretId=cos_secret_id(),
                            SecretKey=cos_secret_key())
            _cos_client = CosS3Client(cfg)
        except Exception:
            _cos_client = None
        return _cos_client


# --------------------------------------------------------------------------
# The name of a file in the object storage
# --------------------------------------------------------------------------

def cos_key(path, project_id=None):
    """The name a file gets in COS.

    The kind of the file (pages, generated, videos...) is the first
    part, then the book, then the name — the same shape as the folders
    on the disk, so the two can be read side by side.
    """
    kind = _kind_of(path)
    name = os.path.basename(path)
    if project_id:
        return posixpath.join(kind, str(project_id), name)
    return posixpath.join(kind, name)


def cos_prefix(folder, project_id=None):
    """The name of a *folder* in COS.

    It ends with a slash, so it can be used as the prefix when the
    files of a folder are looked up.
    """
    kind = _kind_of(folder)
    if project_id:
        prefix = posixpath.join(kind, str(project_id))
    else:
        prefix = kind
    return prefix.rstrip("/") + "/"


def _kind_of(path):
    """Which folder a file belongs to ("pages", "generated", ...)."""
    text = os.path.abspath(path)
    for kind, folder in (
        ("pages", config.PAGES_DIR),
        ("generated", config.GENERATED_DIR),
        ("uploads", config.UPLOAD_DIR),
        ("script_refs", config.SCRIPT_REFS_DIR),
        ("montages", config.MONTAGE_DIR),
        ("videos", config.VIDEOS_DIR),
        ("video_refs", config.VIDEO_REFS_DIR),
        ("video_frames", config.VIDEO_FRAMES_DIR),
    ):
        if text.startswith(os.path.abspath(folder)):
            return kind
    return "misc"


def etag_of(path):
    """A short id of the content, used to skip files already sent."""
    try:
        stat = os.stat(path)
    except OSError:
        return ""
    raw = f"{path}:{stat.st_size}:{int(stat.st_mtime)}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

def upload(path, project_id=None):
    """Send a file to the object storage.

    The file stays on the disk as well, so nothing breaks when the
    object storage is unreachable.  Returns True when the file reached
    COS.
    """
    if not cos_enabled():
        return False
    if not os.path.isfile(path):
        return False
    key = cos_key(path, project_id)
    marker = f"{key}:{etag_of(path)}"
    with _upload_lock:
        if marker in _uploaded:
            return True
    client = _get_client()
    if client is None:
        return False
    content_type = (mimetypes.guess_type(path)[0]
                    or "application/octet-stream")
    try:
        # The body has to be the file itself, not the name of it —
        # the SDK sends whatever it gets.
        with open(path, "rb") as fh:
            client.put_object(
                Bucket=cos_bucket(),
                Key=key,
                Body=fh,
                ContentType=content_type,
            )
    except Exception:
        return False
    with _upload_lock:
        _uploaded.add(marker)
    return True


def upload_tree(folder, project_id=None):
    """Send every file of a folder to the object storage."""
    if not cos_enabled() or not os.path.isdir(folder):
        return 0
    count = 0
    for name in sorted(os.listdir(folder)):
        full = os.path.join(folder, name)
        if os.path.isfile(full) and upload(full, project_id):
            count += 1
    return count


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------

def in_cos(key):
    """Is the file really in the object storage?

    It is used before a redirect to the CDN: when a file never made it
    to the object storage, the redirect would send the browser to a
    page that is not there.  In that case the file is served from the
    server instead.

    The answer is remembered for a while, so the picture pages do not
    ask the object storage about every single file.
    """
    if not cos_enabled():
        return False
    now = time.time()
    with _exists_lock:
        cached = _exists_cache.get(key)
        if cached and now - cached[0] < _EXISTS_TTL:
            return cached[1]
    client = _get_client()
    if client is None:
        return False
    try:
        client.head_object(Bucket=cos_bucket(), Key=key)
        found = True
    except Exception:
        found = False
    with _exists_lock:
        _exists_cache[key] = (now, found)
    return found


def download(path, project_id=None):
    """Fetch a file from the object storage, if it is not on the disk.

    Returns True when the file is there afterwards.
    """
    if os.path.isfile(path):
        return True
    if not cos_enabled():
        return False
    client = _get_client()
    if client is None:
        return False
    key = cos_key(path, project_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Download to a temporary name first, so a half-finished file is
        # never mistaken for a complete one.
        tmp = f"{path}.dl"
        client.get_object(Bucket=cos_bucket(), Key=key, LocalPath=tmp)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.exists(f"{path}.dl"):
                os.remove(f"{path}.dl")
        except OSError:
            pass
        return False


def read_bytes(path, project_id=None):
    """The content of a file, wherever it lives."""
    if not os.path.isfile(path) and not download(path, project_id):
        return None
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def local_path(path, project_id=None):
    """The path of a file, fetched from the object storage if needed.

    This is the helper to use before a file is read *by path* — that is,
    before it is handed to Pillow, PyMuPDF, ffmpeg or `open()`.

    It returns the path when the file is there (on the disk, or after a
    download from COS), and None when it is nowhere to be found.  The
    caller then knows the file is really missing, instead of guessing
    from a failed `os.path.exists()`.
    """
    if not path:
        return None
    if os.path.isfile(path):
        return path
    if download(path, project_id):
        return path
    return None


def cos_modified(path, project_id=None):
    """When a file was last changed in the object storage.

    The time comes back as a number of seconds since 1970, the same
    shape as `os.path.getmtime()`.  It is 0 when the file is not there.
    """
    if not cos_enabled():
        return 0
    client = _get_client()
    if client is None:
        return 0
    try:
        head = client.head_object(Bucket=cos_bucket(),
                                  Key=cos_key(path, project_id))
        # The SDK gives a dict back, with the time as a datetime.
        if hasattr(head, "get"):
            stamp = head.get("Last-Modified")
        else:
            stamp = getattr(head, "last_modified", None)
        if stamp is None:
            return 0
        if hasattr(stamp, "timestamp"):
            return stamp.timestamp()
        return float(stamp)
    except Exception:
        return 0


def list_folder(folder, project_id=None, suffixes=None):
    """The names of the files in a folder, from the disk and from COS.

    A folder that was emptied on the disk (the files live in COS now)
    still has files — so listing the disk alone is not enough.  The names
    of both places are put together, and every name appears once.

    `suffixes` — only the names ending with one of these are returned
    (for example ".mp4").  None means every file.
    """
    names = set()

    # The files on the disk.
    try:
        for name in os.listdir(folder):
            if os.path.isfile(os.path.join(folder, name)):
                names.add(name)
    except OSError:
        pass

    # The files in the object storage.
    if cos_enabled():
        client = _get_client()
        if client is not None:
            prefix = cos_prefix(folder, project_id)
            try:
                resp = client.list_objects(Bucket=cos_bucket(),
                                           Prefix=prefix)
                for item in (resp.get("Contents") or []):
                    key = item.get("Key") or ""
                    name = key[len(prefix):] if key.startswith(prefix) else ""
                    # Only the files directly in this folder.
                    if name and "/" not in name:
                        names.add(name)
            except Exception:
                pass

    if suffixes:
        wanted = tuple(s.lower() for s in suffixes)
        names = {n for n in names if n.lower().endswith(wanted)}
    return sorted(names)


# --------------------------------------------------------------------------
# Deleting
# --------------------------------------------------------------------------

def remove(path, project_id=None):
    """Delete a file, from the disk and from the object storage."""
    deleted = False
    try:
        if os.path.isfile(path):
            os.remove(path)
            deleted = True
    except OSError:
        pass
    if cos_enabled():
        client = _get_client()
        if client is not None:
            try:
                client.delete_object(Bucket=cos_bucket(),
                                     Key=cos_key(path, project_id))
                deleted = True
            except Exception:
                pass
    return deleted


def remove_tree(folder, project_id=None):
    """Delete a whole folder, from the disk and from the object storage."""
    count = 0
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            if remove(os.path.join(folder, name), project_id):
                count += 1
    return count


# --------------------------------------------------------------------------
# The address the browser uses
# --------------------------------------------------------------------------

def cdn_base_url():
    """The address of the CDN, when there is one.

    It is empty when the CDN is not used — then the files are served
    by the server itself.
    """
    return (config.ENV.get("CDN_BASE_URL") or "").strip().rstrip("/")


def cdn_auth_key():
    """The key the signed CDN addresses are made with."""
    return (config.ENV.get("CDN_AUTH_KEY") or "").strip()


def cdn_enabled():
    """True when the files should be served through the CDN."""
    return bool(cdn_base_url() and cdn_auth_key())


def cdn_sign(path, expire=None):
    """The signature of a file, in the way the CDN wants it (TypeA).

    The signature is the md5 of

        path-timestamp-rand-0-key

    and it travels in the URL as

        ?sign=timestamp-rand-0-md5hash

    The CDN checks it against its own clock, so an address that is
    older than the time it is valid for is refused.
    """
    key = cdn_auth_key()
    if not key:
        return ""
    ts = str(int(time.time()))
    rand = hashlib.md5(f"{path}{ts}".encode()).hexdigest()[:16]
    raw = f"{path}-{ts}-{rand}-0-{key}"
    digest = hashlib.md5(raw.encode()).hexdigest()
    return f"{ts}-{rand}-0-{digest}"


def cdn_url(key, expire=None):
    """The signed address of a file in the object storage.

    `key` is the name of the file in COS (not the path on the disk).
    """
    base = cdn_base_url()
    if not base:
        return ""
    # The signature is made over the path, and the path has to start
    # with a slash — the same path that the browser asks for.
    path = "/" + str(key).lstrip("/")
    sign = cdn_sign(path)
    if not sign:
        return ""
    return f"{base}{path}?sign={sign}"


def public_url(path, project_id=None, local_url=None):
    """The address a file is served from.

    With the CDN the file is fetched from the edge (fast, and it does
    not use up the server's bandwidth).  Without it the local address
    is used.

    The plain COS address is **not** used on its own: the bucket is
    private, so a browser that goes straight to COS would get a 403.
    The files are always served either by the CDN (with a signature)
    or by the server (which checks the permission first).
    """
    if cdn_enabled():
        signed = cdn_url(cos_key(path, project_id))
        if signed:
            return signed
    return local_url


# --------------------------------------------------------------------------
# The space that is used
# --------------------------------------------------------------------------

def usage():
    """How much space the media files take, in bytes."""
    total = 0
    count = 0
    for folder in (config.PAGES_DIR, config.GENERATED_DIR, config.UPLOAD_DIR,
                   config.SCRIPT_REFS_DIR, config.MONTAGE_DIR,
                   config.VIDEOS_DIR, config.VIDEO_REFS_DIR,
                   config.VIDEO_FRAMES_DIR):
        for root, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                    count += 1
                except OSError:
                    pass
    return {"bytes": total, "files": count}
