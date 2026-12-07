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
        client.put_object(
            Bucket=cos_bucket(),
            Key=key,
            Body=path,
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

def public_url(path, project_id=None, local_url=None):
    """The address a file is served from.

    With COS the file is fetched straight from the object storage (fast,
    and it does not use up the server's bandwidth).  Without COS the
    local address is used.
    """
    if cos_enabled() and cos_public_url():
        return f"{cos_public_url()}/{cos_key(path, project_id)}"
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
