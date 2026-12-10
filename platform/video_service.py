"""Video generation (Seedance 2.0).

The model is called through the same OpenAI-compatible gateway as the
image model.  A video job is submitted, polled until it is finished and
the result is downloaded into the folder of the book.

A video may also be made with a first frame and a last frame ("首帧" /
"尾帧"): the first frame is cut out of the video of the previous shot
with ffmpeg, the last frame is uploaded by hand.  Both are handed to
the model as `image_with_roles`.

Nothing here is called until the user presses the button, so the work is
only paid for when it is really wanted.
"""

import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from urllib.parse import quote

from . import config, db
from . import storage_service
from .apiclient import APIError, download, get_json, post_json, post_multipart


# The pictures that were already uploaded, so the same file is not sent
# to the gateway over and over again.
_upload_cache = {}
_upload_lock = threading.Lock()


# The model that makes the videos.  It can be changed in the .env file.
VIDEO_MODEL = config.ENV.get("VIDEO_MODEL") or "seedance-2.0"

# The models offered in the interface.  These are the ids the gateway
# really knows; a wrong id is refused with "model not found".
VIDEO_MODELS = [
    {"id": "seedance-2.0", "label": "seedance-2.0（推荐）"},
    {"id": "seedance-2.0-fast", "label": "seedance-2.0-fast（快）"},
    {"id": "seedance-2.0-mini", "label": "seedance-2.0-mini（省）"},
    {"id": "seedance-1-0-pro-fast", "label": "seedance-1.0-pro-fast"},
    {"id": "kling-v3", "label": "kling-v3（可灵）"},
    {"id": "kling-v4", "label": "kling-v4（可灵）"},
    {"id": "viduq3-turbo", "label": "viduq3-turbo（Vidu）"},
    {"id": "muse-video-ext", "label": "muse-video-ext（Meta）"},
]


# --------------------------------------------------------------------------
# What every model family accepts
# --------------------------------------------------------------------------
#
# The models are not all the same: the lengths, the resolutions and the
# extra fields of the request differ.  So every model gets a "spec" that
# says what it can do — the interface reads it and adapts itself, and
# the request is built according to it.

DEFAULT_MODEL_SPEC = {
    # the lengths it makes
    "duration_min": 4,
    "duration_max": 15,
    "duration_default": 5,
    # the resolutions it makes
    "resolutions": ["480p", "720p", "1080p"],
    "resolution_default": "720p",
    # the shapes it makes
    "sizes": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "adaptive"],
    # the field the shape goes into ("size" or "aspect_ratio")
    "size_field": "size",
    # the roles a picture may have (first_frame / last_frame)
    "frame_roles": ["first_frame", "last_frame"],
    # whether it can be given a reference video
    "supports_video_refs": True,
    # the field the sound switch goes into (None = the sound is always on)
    "audio_field": "generate_audio",
    # how many reference pictures it takes
    "max_refs": 9,
}

# Seedance 2.0 in the fast and the small version only makes 720p and
# below — 1080p and 4k are for the standard version alone.
SEEDANCE_20_FAST_SPEC = {
    "resolutions": ["480p", "720p"],
    "resolution_default": "720p",
}

SEEDANCE_20_SPEC = {
    "resolutions": ["480p", "720p", "1080p", "4k"],
    "resolution_default": "720p",
}

# Seedance 1.0 pro fast: short videos, the shape goes into
# "aspect_ratio", and it only takes a first frame — no last frame.
SEEDANCE_10_PRO_FAST_SPEC = {
    "duration_min": 2,
    "duration_max": 12,
    "duration_default": 5,
    "resolutions": ["480p", "720p", "1080p"],
    "resolution_default": "1080p",
    "sizes": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
    "size_field": "aspect_ratio",
    "frame_roles": ["first_frame"],
    "supports_video_refs": False,
}

# Muse is a different family: it makes short videos, only in 720p, it
# has no first/last frame and it always has sound.
MUSE_MODEL_SPEC = {
    "duration_min": 2,
    "duration_max": 10,
    "duration_default": 10,
    "resolutions": ["720p"],
    "resolution_default": "720p",
    "sizes": ["16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3"],
    "size_field": "aspect_ratio",
    "frame_roles": [],
    "supports_video_refs": False,
    "audio_field": None,
    "max_refs": 9,
}

# --------------------------------------------------------------------------
# Kling and Vidu
# --------------------------------------------------------------------------
#
# ⚠️ These specs are written conservatively: they only claim what the
# model almost certainly does.  A spec that claims too much makes the
# request fail at the gateway ("bad parameter"), while a spec that claims
# too little only hides a button.  So when in doubt, leave it out.
#
# After trying a model once, adjust the numbers below:
#   - too long / too short is refused  → change duration_min / max
#   - a resolution is refused         → change resolutions
#   - the first frame is refused      → empty frame_roles
#   - "unexpected field size"         → size_field is "size", not
#                                       "aspect_ratio" (or the reverse)
#   - "unexpected field generate_audio" → set audio_field to None
#   - the model takes more pictures   → raise max_refs

# Kling (可灵).  Both versions take a first frame and put the shape into
# "aspect_ratio".  No sound switch is sent: Kling's audio is a separate
# feature and sending the field could be refused.
KLING_V3_SPEC = {
    "duration_min": 5,
    "duration_max": 10,
    "duration_default": 5,
    "resolutions": ["720p", "1080p"],
    "resolution_default": "720p",
    "sizes": ["16:9", "9:16", "1:1"],
    "size_field": "aspect_ratio",
    "frame_roles": ["first_frame"],
    "supports_video_refs": False,
    "audio_field": None,
    "max_refs": 1,
}

# Kling v4 is the newer one: a last frame and a longer video are likely,
# but still kept modest.
KLING_V4_SPEC = {
    "duration_min": 5,
    "duration_max": 10,
    "duration_default": 5,
    "resolutions": ["720p", "1080p"],
    "resolution_default": "720p",
    "sizes": ["16:9", "9:16", "1:1"],
    "size_field": "aspect_ratio",
    "frame_roles": ["first_frame", "last_frame"],
    "supports_video_refs": False,
    "audio_field": None,
    "max_refs": 1,
}

# Vidu Q3 turbo.  Vidu makes short videos (4 or 8 seconds are the usual
# lengths) and knows the first and the last frame.
VIDU_Q3_TURBO_SPEC = {
    "duration_min": 4,
    "duration_max": 8,
    "duration_default": 4,
    "resolutions": ["720p", "1080p"],
    "resolution_default": "720p",
    "sizes": ["16:9", "9:16", "1:1"],
    "size_field": "aspect_ratio",
    "frame_roles": ["first_frame", "last_frame"],
    "supports_video_refs": False,
    "audio_field": None,
    "max_refs": 1,
}

# The spec of every model that has one of its own.  The models that are
# not in here use the default one (the Seedance 2.0 way).
MODEL_SPECS = {
    "seedance-2.0": SEEDANCE_20_SPEC,
    "seedance-2.0-fast": SEEDANCE_20_FAST_SPEC,
    "seedance-2.0-mini": SEEDANCE_20_FAST_SPEC,
    "seedance-1-0-pro-fast": SEEDANCE_10_PRO_FAST_SPEC,
    "kling-v3": KLING_V3_SPEC,
    "kling-v4": KLING_V4_SPEC,
    "viduq3-turbo": VIDU_Q3_TURBO_SPEC,
    "muse-video-ext": MUSE_MODEL_SPEC,
}


def model_spec(model):
    """What the given model accepts.

    The models that are not listed use the default (Seedance 2.0) rules.
    """
    spec = dict(DEFAULT_MODEL_SPEC)
    spec.update(MODEL_SPECS.get(model or "", {}))
    # The picture roles and the "supports frames" flag always agree.
    spec["supports_frames"] = bool(spec["frame_roles"])
    return spec


def model_supports_frames(model):
    """True when the model can be told the first frame."""
    return bool(model_spec(model)["frame_roles"])


def model_frame_roles(model):
    """The picture roles the model understands."""
    return list(model_spec(model)["frame_roles"])


def model_supports_video_refs(model):
    """True when the model can be given a reference video."""
    return model_spec(model)["supports_video_refs"]

# How long one video may be, in seconds.  The model makes a video of
# every whole second in this range, so the user may type any number
# between the two ends.
VIDEO_DURATION_MIN = 4
VIDEO_DURATION_MAX = 15

# The length a video gets when nothing else is said.
DEFAULT_VIDEO_DURATION = 8

# The lengths the model offers, for the record and for the interface.
VIDEO_DURATIONS = list(range(VIDEO_DURATION_MIN, VIDEO_DURATION_MAX + 1))

# The sizes one video may have.
VIDEO_SIZES = ["16:9", "9:16", "1:1", "4:3", "3:4"]

# The resolutions one video may have.  The first one is the default.
VIDEO_RESOLUTIONS = ["480p", "720p", "1080p"]

# The resolution used when nothing else is said.
DEFAULT_VIDEO_RESOLUTION = "480p"

# The formats the gateway accepts for a reference video.
VIDEO_REF_EXT = {".mp4", ".mov", ".webm"}

# The largest reference video the gateway takes (50MB).
VIDEO_REF_MAX_BYTES = 50 * 1024 * 1024

# How many reference videos one job may get.
VIDEO_REF_MAX_COUNT = 3

# --------------------------------------------------------------------------
# First frame / last frame
# --------------------------------------------------------------------------

# The formats a first or a last frame picture may have.
VIDEO_FRAME_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

# The largest first/last frame picture the gateway takes (20MB).
VIDEO_FRAME_MAX_BYTES = 20 * 1024 * 1024

# The size of the picture that is cut out of a video.
VIDEO_FRAME_WIDTH = 1280

# The name of the ffmpeg program.  It is often not on the PATH of a
# server, so the path can be set in the .env file.
FFMPEG_BIN = (config.ENV.get("FFMPEG_BIN") or shutil.which("ffmpeg")
               or "/usr/local/bin/ffmpeg" or "ffmpeg")

# The roles the model knows for a picture with a role.
VIDEO_FRAME_ROLES = ("first_frame", "last_frame")


def ffmpeg_available():
    """True when ffmpeg can be used to cut a frame out of a video."""
    if not FFMPEG_BIN:
        return False
    return os.path.isfile(FFMPEG_BIN) or shutil.which(FFMPEG_BIN) is not None


def extract_last_frame(video_path, out_path=None, project_id=None):
    """Cut the last frame out of a video and return the path of the picture.

    ffmpeg is used for that: it seeks to the very end of the video and
    writes the last picture it finds.  The picture is scaled down a bit,
    so it does not become too big for the gateway.

    Returns the path of the picture, or None when ffmpeg is not there or
    the video cannot be read.
    """
    if not video_path:
        return None
    # The video may be in the object storage rather than on the disk, so
    # it is fetched before ffmpeg tries to read it.
    local = storage_service.local_path(video_path, project_id)
    if not local:
        return None
    video_path = local
    if not ffmpeg_available():
        return None

    if out_path is None:
        folder = config.project_video_frames_dir(project_id)
        os.makedirs(folder, exist_ok=True)
        stem = os.path.splitext(os.path.basename(video_path))[0]
        out_path = os.path.join(folder, f"{stem}_last.jpg")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    cmd = [
        FFMPEG_BIN, "-y", "-sseof", "-3", "-i", video_path,
        "-update", "1", "-q:v", "2",
        "-vf", f"scale='min({VIDEO_FRAME_WIDTH},iw)':-2",
        out_path,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, timeout=180)
    except Exception:
        return None
    if res.returncode != 0 or not os.path.isfile(out_path):
        return None
    try:
        if os.path.getsize(out_path) <= 0:
            os.remove(out_path)
            return None
    except OSError:
        return None
    return out_path


def newest_video_file(project_id=None, exclude=None):
    """The newest video of a book, or None when it has none yet.

    The file that was written last is the newest one, so it is the one
    whose last frame is used as the first frame of the next video.

    The videos may be in the object storage rather than on the disk, so
    the folder is listed in both places.
    """
    folder = video_dir(project_id)
    names = storage_service.list_folder(
        folder, project_id, suffixes=(".mp4", ".webm", ".mov"))
    best = None
    best_stamp = 0
    for name in names:
        if exclude and name == exclude:
            continue
        path = os.path.join(folder, name)
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            # Not on the disk: ask the object storage how old it is.
            stamp = storage_service.cos_modified(path, project_id)
            if not stamp:
                continue
        if stamp >= best_stamp:
            best_stamp = stamp
            best = path
    return best


def first_frame_from_previous_video(project_id=None, video_file=None,
                                    source=None):
    """Make the first frame of a video out of the video of the previous shot.

    source: the name of the video to take the frame from — normally the
            video of the previous shot.  When it is empty, the newest
            video of the book is used.

    The last picture of that video is cut out and returned.  None is
    returned when there is no video yet or when ffmpeg is not available.
    """
    folder = config.project_video_frames_dir(project_id)
    os.makedirs(folder, exist_ok=True)

    # The video of the previous shot — the one this frame has to match.
    video_path = None
    if source:
        video_path = _find_local_video(source, project_id, kind="prev")
        if not video_path:
            video_path = _find_local_video(source, project_id)
    if not video_path:
        # No video was named, so the newest one of the book is used.
        video_path = newest_video_file(project_id, exclude=video_file)
    if not video_path:
        return None

    stem = os.path.splitext(os.path.basename(video_path))[0]
    out_path = os.path.join(folder, f"{stem}_last.jpg")
    path = extract_last_frame(video_path, out_path, project_id)
    if not path:
        return None
    return {
        "file": os.path.basename(path),
        "name": f"{os.path.basename(video_path)} 的最后一帧",
        "url": (f"/files/video_frames/{project_id}/{os.path.basename(path)}"
                if project_id
                else f"/files/video_frames/{os.path.basename(path)}"),
        "source": os.path.basename(video_path),
    }


def normalize_frame_refs(frames):
    """Bring the first/last frame pictures into a simple form.

    Every entry becomes {role, file}.  A plain string is taken as the
    first frame.  Only one picture per role is kept — the model takes
    one first frame and one last frame.
    """
    if isinstance(frames, (str, dict)):
        frames = [frames]
    out = []
    for ref in frames or []:
        if not ref:
            continue
        if isinstance(ref, dict):
            role = str(ref.get("role") or "first_frame").strip()
            name = str(ref.get("file") or ref.get("name") or "").strip()
        else:
            role = "first_frame"
            name = str(ref).strip()
        if role not in VIDEO_FRAME_ROLES:
            role = "first_frame"
        if not name:
            continue
        if any(item["role"] == role for item in out):
            continue
        out.append({"role": role, "file": name})
    return out


def _find_local_frame(frame_ref, project_id=None):
    """Find the file of a local first/last frame picture.

    Returns the path of the picture, or None when the reference already
    is a URL.
    """
    if frame_ref.startswith(("http://", "https://", "asset://", "data:")):
        return None
    candidates = [
        os.path.join(config.project_video_frames_dir(project_id), frame_ref),
        os.path.join(config.VIDEO_FRAMES_DIR, frame_ref),
        frame_ref,
        os.path.join(config.project_generated_dir(project_id), frame_ref),
        os.path.join(config.project_pages_dir(project_id), frame_ref),
        os.path.join(config.project_uploads_dir(project_id), frame_ref),
        os.path.join(config.project_montages_dir(project_id), frame_ref),
        os.path.join(config.GENERATED_DIR, frame_ref),
        os.path.join(config.PAGES_DIR, frame_ref),
        os.path.join(config.UPLOAD_DIR, frame_ref),
        os.path.join(config.MONTAGE_DIR, frame_ref),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


def clamp_duration(seconds, default=None, minimum=None, maximum=None):
    """Bring a length into the range the model accepts.

    The model makes a video of every whole second between
    VIDEO_DURATION_MIN and VIDEO_DURATION_MAX, so a length is rounded to
    a whole number and kept inside that range.  Something that is not a
    number at all falls back to the default.

    The bounds can be given for a model that has its own range — Muse
    makes videos of 2 to 10 seconds, for example.
    """
    if default is None:
        default = DEFAULT_VIDEO_DURATION
    if minimum is None:
        minimum = VIDEO_DURATION_MIN
    if maximum is None:
        maximum = VIDEO_DURATION_MAX
    try:
        value = int(round(float(seconds)))
    except (TypeError, ValueError):
        value = int(default)
    if value < minimum:
        return minimum
    if value > maximum:
        return maximum
    return value


def video_dir(project_id=None):
    """The folder that holds the videos of one book."""
    return config.project_dir(project_id, "videos")


def _meta_file(project_id=None):
    """The metadata file of one book (None = the shared file)."""
    safe = config._safe_project_id(project_id)
    if not safe:
        return os.path.join(config.DATA_DIR, "video_meta.json")
    folder = os.path.join(config.DATA_DIR, "video_meta")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{safe}.json")


def load_video_meta(project_id=None):
    """Return {filename: {...}} metadata of the videos of one book."""
    key = config._safe_project_id(project_id) or "__shared__"
    return db.get(db.NS_VIDEO_META, key, {}) or {}


def save_video_meta(meta, project_id=None):
    """Persist the metadata of the videos of one book."""
    key = config._safe_project_id(project_id) or "__shared__"
    db.put(db.NS_VIDEO_META, key, meta)
    return meta


def record_video(item, project_id=None):
    """Remember what a video was made from."""
    meta = load_video_meta(project_id)
    meta[item["file"]] = {
        "prompt": item.get("prompt", ""),
        "refs": item.get("refs", []),
        "video_refs": item.get("video_refs", []),
        "frame_refs": item.get("frame_refs", []),
        "model": item.get("model", ""),
        "duration": item.get("duration", DEFAULT_VIDEO_DURATION),
        "size": item.get("size", ""),
    }
    save_video_meta(meta, project_id)
    return meta


def forget_video(file_name, project_id=None):
    """Drop one video from the metadata store."""
    meta = load_video_meta(project_id)
    if meta.pop(file_name, None) is not None:
        save_video_meta(meta, project_id)


def _find_local_image(image_ref, project_id=None):
    """Find the file of a local image reference.

    Returns the path of the picture, or None when the reference already is
    a URL.

    A picture that is not on the disk may still be in the object storage,
    so it is fetched from there — otherwise the first frame of the next
    video would silently be missing after the files were moved to COS.
    """
    if image_ref.startswith(("http://", "https://", "asset://", "data:")):
        return None
    candidates = [
        image_ref,
        os.path.join(config.project_generated_dir(project_id), image_ref),
        os.path.join(config.project_pages_dir(project_id), image_ref),
        os.path.join(config.project_script_refs_dir(project_id), image_ref),
        os.path.join(config.project_uploads_dir(project_id), image_ref),
        os.path.join(config.project_montages_dir(project_id), image_ref),
        os.path.join(video_dir(project_id), image_ref),
        os.path.join(config.GENERATED_DIR, image_ref),
        os.path.join(config.PAGES_DIR, image_ref),
        os.path.join(config.UPLOAD_DIR, image_ref),
        os.path.join(config.MONTAGE_DIR, image_ref),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    # Not on the disk: it may be in the object storage.  Only the folder
    # of this book is tried here — the shared folders have no project id.
    if project_id:
        for base in (config.project_generated_dir(project_id),
                     config.project_pages_dir(project_id),
                     config.project_script_refs_dir(project_id),
                     config.project_uploads_dir(project_id),
                     config.project_montages_dir(project_id)):
            cand = os.path.join(base, os.path.basename(image_ref))
            found = storage_service.local_path(cand, project_id)
            if found:
                return found
    return None


def _safe_upload_name(path):
    """A file name the gateway can put into a public URL.

    The uploaded file keeps its name in the URL it gets.  Spaces and
    non-ASCII characters would end up unescaped in that URL, and the
    video API refuses such a URL.  So the name is made safe here: only
    letters, digits, dots, dashes and underscores.
    """
    stem, ext = os.path.splitext(os.path.basename(path))
    ext = ext.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        ext = ".png"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not safe:
        safe = "reference"
    return (safe[:80] or "reference") + ext


def _safe_video_upload_name(path):
    """A file name the gateway can put into a public URL for a video.

    Same idea as _safe_upload_name(), but the video upload only takes
    MP4, MOV and WebM — the gateway checks the real content, so the
    extension has to match.
    """
    stem, ext = os.path.splitext(os.path.basename(path))
    ext = ext.lower()
    if ext not in VIDEO_REF_EXT:
        ext = ".mp4"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not safe:
        safe = "reference"
    return (safe[:80] or "reference") + ext


def _encode_url(url):
    """Percent-encode the parts of a URL that must not stay raw.

    A public URL that still carries a space or a Chinese character is
    refused by the video API ("unescaped whitespace"), so it is encoded
    here before it is sent.
    """
    if not url:
        return url
    # Keep the scheme, the host and the path separators as they are.
    return quote(url, safe=":/?&=#%+@!$,'()*-._~")


def upload_image(path, proxy=None):
    """Upload a picture and return its public URL.

    The video model only accepts pictures that are reachable over the
    internet (a public https URL or an approved asset:// id), so a local
    file has to be uploaded to the gateway first.

    The same picture is only uploaded once — the uploaded file stays
    available for a few days, so its URL is remembered.
    """
    key = os.path.abspath(path)
    with _upload_lock:
        cached = _upload_cache.get(key)
    if cached and cached[1] > time.time():
        return cached[0]

    url = f"{config.APIMART_BASE}/uploads/images?retention_days=3"
    with open(path, "rb") as fh:
        content = fh.read()
    # The gateway builds the public URL out of the file name, so a name
    # with spaces or Chinese characters would end up in the URL as it is.
    # It refuses such a URL ("unescaped whitespace"), so the name is
    # made safe here.
    name = _safe_upload_name(path)
    mime = mimetypes.guess_type(path)[0] or "image/png"
    res = post_multipart(url, "file", name, content,
                         config.APIMART_KEY, proxy, timeout=300,
                         content_type=mime)
    if isinstance(res, dict) and res.get("url"):
        public_url = _encode_url(res["url"])
        expires = float(res.get("expires_at") or 0)
        # Keep the entry a little shorter than the file itself lives.
        ttl = max(60.0, expires - time.time() - 300) if expires else 3600
        with _upload_lock:
            _upload_cache[key] = (public_url, time.time() + ttl)
        return public_url
    err = (res.get("error") or {}) if isinstance(res, dict) else {}
    raise APIError(err.get("message") or f"upload failed: {str(res)[:200]}")


def upload_video(path, proxy=None):
    """Upload a video and return its public URL.

    A reference video has to be reachable over the internet, so a local
    file is uploaded to the gateway first — the same way a picture is.

    The same video is only uploaded once; the uploaded file stays
    available for a few days, so its URL is remembered.
    """
    key = os.path.abspath(path)
    with _upload_lock:
        cached = _upload_cache.get(key)
    if cached and cached[1] > time.time():
        return cached[0]

    url = f"{config.APIMART_BASE}/uploads/videos?retention_days=3"
    with open(path, "rb") as fh:
        content = fh.read()
    # The gateway builds the public URL out of the file name, so a name
    # with spaces or Chinese characters would end up in the URL as it is.
    # It refuses such a URL ("unescaped whitespace"), so the name is
    # made safe here.
    name = _safe_video_upload_name(path)
    mime = mimetypes.guess_type(path)[0] or "video/mp4"
    res = post_multipart(url, "file", name, content,
                         config.APIMART_KEY, proxy, timeout=600,
                         content_type=mime)
    if isinstance(res, dict) and res.get("url"):
        public_url = _encode_url(res["url"])
        expires = float(res.get("expires_at") or 0)
        # Keep the entry a little shorter than the file itself lives.
        ttl = max(60.0, expires - time.time() - 300) if expires else 3600
        with _upload_lock:
            _upload_cache[key] = (public_url, time.time() + ttl)
        return public_url
    err = (res.get("error") or {}) if isinstance(res, dict) else {}
    raise APIError(err.get("message") or f"upload failed: {str(res)[:200]}")


def _resolve_image(image_ref, project_id=None, proxy=None):
    """Turn a local filename into something the API understands.

    The video API only accepts public URLs, so a local picture is uploaded
    to the gateway and the URL of the uploaded file is used.
    """
    if image_ref.startswith(("http://", "https://", "asset://")):
        # A URL that was handed in directly may still carry a space or a
        # Chinese character; the API refuses those.
        return _encode_url(image_ref)
    path = _find_local_image(image_ref, project_id)
    if not path:
        raise FileNotFoundError(f"image not found: {image_ref}")
    return upload_image(path, proxy)


def _find_local_video(video_ref, project_id=None, kind=None):
    """Find the file of a local video reference.

    kind: "upload" (a video that was uploaded by hand) or "prev" (a video
    that this book already has, e.g. the one of the previous shot).

    Returns the path of the video, or None when the reference already is
    a URL.
    """
    if video_ref.startswith(("http://", "https://", "asset://", "data:")):
        return None
    if kind == "upload":
        folders = [
            os.path.join(config.project_video_refs_dir(project_id), video_ref),
            os.path.join(config.VIDEO_REFS_DIR, video_ref),
        ]
    elif kind == "prev":
        folders = [
            os.path.join(video_dir(project_id), video_ref),
            os.path.join(config.VIDEOS_DIR, video_ref),
        ]
    else:
        folders = [
            video_ref,
            os.path.join(config.project_video_refs_dir(project_id), video_ref),
            os.path.join(video_dir(project_id), video_ref),
            os.path.join(config.VIDEO_REFS_DIR, video_ref),
            os.path.join(config.VIDEOS_DIR, video_ref),
        ]
    for cand in folders:
        if cand and os.path.isfile(cand):
            return cand
    # Not on the disk: it may be in the object storage.
    for cand in folders:
        if not cand:
            continue
        found = storage_service.local_path(cand, project_id)
        if found:
            return found
    return None


def _resolve_video(video_ref, project_id=None, proxy=None, kind=None):
    """Turn a local video name into something the API understands.

    The video API only accepts public URLs, so a local video is uploaded
    to the gateway and the URL of the uploaded file is used.
    """
    if video_ref.startswith(("http://", "https://", "asset://")):
        # A URL that was handed in directly may still carry a space or a
        # Chinese character; the API refuses those.
        return _encode_url(video_ref)
    path = _find_local_video(video_ref, project_id, kind)
    if not path:
        raise FileNotFoundError(f"video not found: {video_ref}")
    return upload_video(path, proxy)


def normalize_video_refs(video_refs):
    """Bring the reference videos into a simple form.

    Every entry becomes {file, kind}.  A plain string is a file name
    without a kind — the file is then looked for in every folder.
    """
    out = []
    for ref in video_refs or []:
        if not ref:
            continue
        if isinstance(ref, dict):
            name = str(ref.get("file") or ref.get("name") or "").strip()
            kind = ref.get("type") or ref.get("kind") or None
        else:
            name = str(ref).strip()
            kind = None
        if not name:
            continue
        out.append({"file": name, "kind": kind})
        if len(out) >= VIDEO_REF_MAX_COUNT:
            break
    return out


def _resolve_videos(video_refs, project_id=None, proxy=None):
    """Turn a list of video references into a list of public URLs."""
    out = []
    for ref in normalize_video_refs(video_refs):
        out.append(_resolve_video(ref["file"], project_id, proxy, ref["kind"]))
    return out


def _resolve_frame(frame_ref, project_id=None, proxy=None):
    """Turn a local first/last frame picture into a public URL.

    The video model only accepts pictures that are reachable over the
    internet, so a local picture is uploaded to the gateway and the URL
    of the uploaded file is used.
    """
    if frame_ref.startswith(("http://", "https://", "asset://")):
        return _encode_url(frame_ref)
    path = _find_local_frame(frame_ref, project_id)
    if not path:
        raise FileNotFoundError(f"frame image not found: {frame_ref}")
    return upload_image(path, proxy)


def _resolve_frames(frame_refs, project_id=None, proxy=None):
    """Turn the first/last frame pictures into `image_with_roles`."""
    out = []
    for ref in normalize_frame_refs(frame_refs):
        out.append({
            "url": _resolve_frame(ref["file"], project_id, proxy),
            "role": ref["role"],
        })
    return out


def generate_video(prompt, refs=None, model=None, duration=None, size="16:9",
                   out_dir=None, label=None, project_id=None,
                   resolution=None, generate_audio=True, video_refs=None,
                   frame_refs=None, dry_run=False):
    """Submit one video job, poll it and download the result.

    refs: list of reference image filenames or URLs.
    video_refs: list of reference video filenames or URLs (the "参考视频").
    frame_refs: list of {role, file} — the "首帧" (first_frame) and the
                "尾帧" (last_frame) of the video.  The model does not
                accept them together with the reference images or the
                reference videos, so they win over both of them.
    dry_run: only build the payload and return it — no call is made to
             the gateway, so nothing is paid for.
    Returns a dict with the saved path and metadata.
    """
    model = model or VIDEO_MODEL
    out_dir = out_dir or video_dir(project_id)
    os.makedirs(out_dir, exist_ok=True)
    proxy = config.get_proxy()

    # What this model accepts — the lengths, the shape, the sound, the
    # first/last frame.  The models are not all the same, so the request
    # is built according to the model that was picked.
    spec = model_spec(model)
    seconds = clamp_duration(duration, spec["duration_default"],
                              spec["duration_min"], spec["duration_max"])
    if resolution not in spec["resolutions"]:
        resolution = spec["resolution_default"]

    payload = {
        "model": model,
        "prompt": prompt,
        "duration": seconds,
        spec["size_field"]: size or spec["sizes"][0],
        "resolution": resolution,
    }
    # The sound switch only exists for the models that have one — Muse
    # always has sound, so the field is left out there.
    if spec["audio_field"]:
        payload[spec["audio_field"]] = bool(generate_audio)

    # The first/last frame pictures, but only the roles this model
    # understands — Seedance 1.0 pro fast takes a first frame but no
    # last frame, and Muse takes none at all.
    frames = [f for f in normalize_frame_refs(frame_refs)
              if f["role"] in spec["frame_roles"]]
    if not spec["supports_video_refs"]:
        video_refs = []

    if dry_run:
        # Nothing is sent to the gateway: the pictures and the videos are
        # not even uploaded, so nothing is paid for.  The payload only
        # shows what *would* be sent.
        if frames:
            payload["image_with_roles"] = [
                {"url": f["file"], "role": f["role"]} for f in frames
            ]
        else:
            payload["image_urls"] = list(refs or [])[:spec["max_refs"]]
            if spec["supports_video_refs"]:
                payload["video_urls"] = [
                    r["file"] for r in normalize_video_refs(video_refs)
                ]
        return {
            "dry_run": True,
            "payload": payload,
            "model": model,
            "prompt": prompt,
            "refs": refs or [],
            "video_refs": video_refs or [],
            "frame_refs": frames,
            "duration": seconds,
            "size": size or "16:9",
        }

    if frames:
        # The first/last frame pictures are handed to the model with
        # their role.  The model does not accept them together with the
        # reference images or the reference videos, so only they are
        # sent.
        payload["image_with_roles"] = _resolve_frames(frames, project_id,
                                                      proxy)
    else:
        if refs:
            payload["image_urls"] = [
                _resolve_image(r, project_id, proxy)
                for r in refs
            ][:spec["max_refs"]]
        if video_refs and spec["supports_video_refs"]:
            # The reference videos are handed to the model as `video_urls`.
            payload["video_urls"] = _resolve_videos(video_refs, project_id,
                                                    proxy)

    resp = post_json(f"{config.APIMART_BASE}/videos/generations", payload,
                     config.APIMART_KEY, proxy)
    if isinstance(resp, dict) and "error" in resp:
        raise APIError(resp["error"].get("message", "generation rejected"))

    tasks = (resp.get("data") or []) if isinstance(resp, dict) else []
    task_id = tasks[0].get("task_id") if tasks else None
    if not task_id:
        raise APIError(f"no task id returned: {str(resp)[:300]}")

    deadline = time.time() + 1800
    while time.time() < deadline:
        time.sleep(5)
        res = get_json(f"{config.APIMART_BASE}/tasks/{task_id}",
                       config.APIMART_KEY, proxy)
        data = (res.get("data") or {}) if isinstance(res, dict) else {}
        status = data.get("status")
        if status == "completed":
            videos = (data.get("result") or {}).get("videos") or []
            if not videos:
                raise APIError("task completed without a video")
            url = videos[0]["url"][0] if isinstance(videos[0].get("url"), list) \
                else videos[0].get("url")
            if not url:
                raise APIError("task completed without a video")
            # The address of the finished file may carry a space or a
            # Chinese character as well, so it is encoded here.
            blob = download(_encode_url(url), proxy)
            stem = label or f"video_{uuid.uuid4().hex[:8]}"
            name = f"{stem}.mp4"
            path = os.path.join(out_dir, name)
            with open(path, "wb") as fh:
                fh.write(blob)
            # The video also goes to the object storage, so the server
            # disk does not fill up with videos.
            try:
                from . import storage_service
                storage_service.upload(path, project_id)
            except Exception:
                pass
            return {
                "file": name,
                "path": path,
                "url": f"/files/videos/{name}",
                "task_id": task_id,
                "prompt": prompt,
                "refs": refs or [],
                "video_refs": video_refs or [],
                "frame_refs": frames,
                "model": model,
                "duration": seconds,
                "size": size or "16:9",
                "bytes": len(blob),
            }
        if status in ("failed", "error", "cancelled", "expired"):
            raise APIError(f"task {task_id} {status}: {data.get('error')}")

    raise APIError(f"task {task_id} timed out")
