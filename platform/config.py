"""Configuration, .env loading, proxy detection and workspace paths."""

import json
import os
import subprocess
import threading

from . import db

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)

# Guards the generated-image metadata, which several parallel requests
# may want to write at the same time.
_GENERATED_META_LOCK = threading.Lock()


def _env_path(key, default):
    """A folder from the environment, or the default."""
    return os.environ.get(key) or os.path.abspath(
        (config_env_value(key) or default))


def config_env_value(key):
    """One value from the .env file (read without the full config)."""
    for path in (os.path.join(APP_DIR, ".env"), os.path.join(ROOT, ".env")):
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, _, value = line.partition("=")
                    if name.strip() == key:
                        return value.strip().strip("'\"")
        except Exception:
            pass
    return ""


# The metadata and the big media files live in their own folders, so on
# the server they can be put on a bigger disk (or a network mount).
DATA_DIR = _env_path("DATA_DIR", os.path.join(APP_DIR, "data"))
WORK_DIR = _env_path("WORK_DIR", os.path.join(APP_DIR, "workspace"))
UPLOAD_DIR = os.path.join(WORK_DIR, "uploads")
PAGES_DIR = os.path.join(WORK_DIR, "pages")
GENERATED_DIR = os.path.join(WORK_DIR, "generated")
MONTAGE_DIR = os.path.join(WORK_DIR, "montages")
SCRIPT_REFS_DIR = os.path.join(WORK_DIR, "script_refs")
VIDEOS_DIR = os.path.join(WORK_DIR, "videos")
# The videos that are uploaded by hand and handed to the model as a
# reference (the "参考视频" of a video workspace).
VIDEO_REFS_DIR = os.path.join(WORK_DIR, "video_refs")
# The pictures that are used as the first or the last frame of a video
# (the "首帧" / "尾帧" of a video workspace).
VIDEO_FRAMES_DIR = os.path.join(WORK_DIR, "video_frames")
STATIC_DIR = os.path.join(APP_DIR, "static")

for _d in (DATA_DIR, UPLOAD_DIR, PAGES_DIR, GENERATED_DIR, MONTAGE_DIR,
           SCRIPT_REFS_DIR, VIDEOS_DIR, VIDEO_REFS_DIR, VIDEO_FRAMES_DIR):
    os.makedirs(_d, exist_ok=True)

SAVED_PROMPTS_FILE = os.path.join(DATA_DIR, "saved_prompts.json")

# The pages of every book live in their own folder, so switching books
# never mixes up the pictures of two different PDFs.
LEGACY_PAGES_DIR = PAGES_DIR


def _safe_project_id(project_id):
    """Turn a project id into something safe to use as a folder name."""
    return "".join(c for c in str(project_id or "") if c.isalnum() or c in "-_")


def project_dir(project_id, kind):
    """The folder that holds the files of one book.

    Every book gets its own folder for every kind of file, so a book only
    ever sees its own pictures — never the files of another book.
    """
    base = {
        "pages": PAGES_DIR,
        "generated": GENERATED_DIR,
        "uploads": UPLOAD_DIR,
        "script_refs": SCRIPT_REFS_DIR,
        "montages": MONTAGE_DIR,
        "videos": VIDEOS_DIR,
        "video_refs": VIDEO_REFS_DIR,
        "video_frames": VIDEO_FRAMES_DIR,
    }.get(kind)
    if not base:
        raise ValueError(f"unknown file kind: {kind}")
    safe = _safe_project_id(project_id)
    if not safe:
        # No project yet (e.g. a plain API call): use the shared folder.
        os.makedirs(base, exist_ok=True)
        return base
    path = os.path.join(base, safe)
    os.makedirs(path, exist_ok=True)
    return path


def project_pages_dir(project_id):
    """The folder that holds the page images of one book."""
    return project_dir(project_id, "pages")


def project_generated_dir(project_id):
    """The folder that holds the generated images of one book."""
    return project_dir(project_id, "generated")


def project_uploads_dir(project_id):
    """The folder that holds the uploaded PDFs of one book."""
    return project_dir(project_id, "uploads")


def project_script_refs_dir(project_id):
    """The folder that holds the storyboard reference images of one book."""
    return project_dir(project_id, "script_refs")


def project_montages_dir(project_id):
    """The folder that holds the montages of one book."""
    return project_dir(project_id, "montages")


def project_video_refs_dir(project_id):
    """The folder that holds the uploaded reference videos of one book."""
    return project_dir(project_id, "video_refs")


def project_video_frames_dir(project_id):
    """The folder that holds the first/last frame pictures of one book."""
    return project_dir(project_id, "video_frames")

# --------------------------------------------------------------------------
# .env
# --------------------------------------------------------------------------


def _read_env_file(path):
    data = {}
    if not os.path.exists(path):
        return data
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'\"")
            if key:
                data[key] = value
    return data


def load_env():
    """Project .env wins over the app-level .env.

    The real environment comes last, so a value set by systemd
    (EnvironmentFile) overrides what is written in a file.
    """
    merged = {}
    merged.update(_read_env_file(os.path.join(APP_DIR, ".env")))
    merged.update(_read_env_file(os.path.join(ROOT, ".env")))
    for key, value in os.environ.items():
        if value:
            merged[key] = value
    return merged


ENV = load_env()

APIMART_BASE = (ENV.get("API_BASE") or "https://api.apimart.ai/v1").rstrip("/")
APIMART_KEY = ENV.get("API_KEY") or ""
IMAGE_MODEL = ENV.get("MODEL") or "gpt-image-2"
VISION_MODEL = ENV.get("VISION_MODEL") or "gpt-4o"

DEEPSEEK_BASE = (ENV.get("DEEPSEEK_BASE") or "https://api.deepseek.com/v1").rstrip("/")
DEEPSEEK_KEY = ENV.get("DEEPSEEK_API_KEY") or ""
DEEPSEEK_MODEL = ENV.get("DEEPSEEK_MODEL") or "deepseek-chat"

# Anthropic's own API.  This is optional: when it is empty the Claude
# models are called through the Apimart gateway instead.
ANTHROPIC_BASE = (ENV.get("ANTHROPIC_BASE")
                   or "https://api.anthropic.com/v1").rstrip("/")
ANTHROPIC_KEY = ENV.get("ANTHROPIC_API_KEY") or ""
# The Claude Opus model used when the user picks Claude Opus 5.5.
ANTHROPIC_OPUS_MODEL = (ENV.get("ANTHROPIC_OPUS_MODEL")
                         or "claude-opus-5-5")

# The model that writes the storyboard script.  It should be a *vision*
# model: the picture-book illustrations are sent along with the text, so
# the description of every frame is based on what is actually drawn.
STORYBOARD_MODEL = ENV.get("STORYBOARD_MODEL") or "gpt-4o"

# How many tokens the script model may use.  The reasoning models (Claude
# Opus and friends) spend a big part of the budget on thinking, so the
# limit has to be generous — otherwise the answer runs out of room
# before the model has written anything.
STORYBOARD_MAX_TOKENS = int(ENV.get("STORYBOARD_MAX_TOKENS") or 32000)

# The reasoning models can be told to think less (or not at all).  That
# makes them faster and cheaper, and leaves more of the budget for the
# script itself.  Set to "disabled" or "low" to turn it on.
STORYBOARD_THINKING = (ENV.get("STORYBOARD_THINKING") or "disabled").strip()

# Model families that can read images through the OpenAI-compatible
# endpoint.  DeepSeek's chat model is text-only, so the pages are only
# attached for these.
VISION_MODEL_PREFIXES = (
    "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-6", "chatgpt-4o",
    "claude-", "gemini-", "grok-4", "qwen3.8", "glm-5", "kimi-k3", "step-3.7",
    "minimax-m3", "omni-",
)

# The script models offered in the UI.  The first one is the default.
STORYBOARD_MODELS = [
    {"id": "gpt-4o", "label": "gpt-4o（看图，推荐）"},
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5（看图，最强）"},
    {"id": "gpt-5.4", "label": "gpt-5.4（看图）"},
    {"id": "gpt-5.2", "label": "gpt-5.2（看图）"},
    {"id": "gemini-3.1-pro-preview", "label": "gemini-3.1-pro（看图）"},
    {"id": "claude-sonnet-5-5", "label": "claude-sonnet-5-5（看图）"},
    {"id": "grok-4.7", "label": "grok-4.7（看图）"},
    {"id": "deepseek-chat", "label": "deepseek-chat（只看文字）"},
]


def is_vision_model(name):
    """True when the model can read images through the chat endpoint."""
    n = (name or "").strip().lower()
    if not n:
        return False
    if n.startswith("deepseek"):
        # The DeepSeek chat models are text-only.
        return False
    return any(n.startswith(p) for p in VISION_MODEL_PREFIXES)


def is_anthropic_model(name):
    """True when the model is served by Anthropic itself.

    Claude models normally come through the Apimart gateway, but when an
    Anthropic key is configured the models can be called directly.
    """
    n = (name or "").strip().lower()
    return n.startswith("claude-") and bool(ANTHROPIC_KEY)


def is_opus_model(name):
    """True for the Claude Opus family (the strongest Claude models)."""
    n = (name or "").strip().lower()
    return n.startswith("claude-opus")


def supports_thinking_setting(name):
    """True when the model understands the "thinking" / "reasoning_effort"
    setting.

    Only the Claude models and the newer OpenAI models have it; sending
    it to a model that does not know the field makes the request fail.
    """
    n = (name or "").strip().lower()
    if not n:
        return False
    return (n.startswith("claude-") or n.startswith("gpt-5")
            or n.startswith("gpt-6"))


def thinking_payload(model, level=None):
    """Return the extra request fields that control how much a model
    thinks before it answers.

    The gateway expects "reasoning_effort" for every model that has the
    setting.  The Anthropic-style "thinking": {"type": ...} is *not*
    accepted there: the gateway manages the type itself and only lets
    "display" be chosen, so sending the type makes the request fail
    with "thinking.type is managed by the model".

    An empty dict means: send nothing (the model thinks as it likes).
    """
    level = (level or STORYBOARD_THINKING or "").strip().lower()
    if not level or level in ("default", "none", "off"):
        return {}
    if not supports_thinking_setting(model):
        return {}
    if level == "disabled":
        # "minimal" is the smallest budget the models understand.
        return {"reasoning_effort": "minimal"}
    if level in ("low", "medium", "high"):
        return {"reasoning_effort": level}
    return {}


# The Apimart gateway and Anthropic itself do not always use the same
# name for the same model.  This maps the name shown in the UI to the
# name Anthropic expects.
ANTHROPIC_MODEL_NAMES = {
    "claude-opus-5-5": "claude-opus-5-5",
    "claude-opus-5": "claude-opus-5",
    "claude-opus-4-8": "claude-opus-4-8",
    "claude-opus-4-7": "claude-opus-4-7",
    "claude-opus-4-6": "claude-opus-4-6",
    "claude-sonnet-5-5": "claude-sonnet-5-5",
    "claude-sonnet-5": "claude-sonnet-5",
    "claude-sonnet-4-6": "claude-sonnet-4-6",
    "claude-haiku-5-5": "claude-haiku-5-5",
    "claude-haiku-4-5": "claude-haiku-4-5",
}


def anthropic_model_name(name):
    """Return the Anthropic name for a model id from the UI."""
    n = (name or "").strip().lower()
    if n in ANTHROPIC_MODEL_NAMES:
        return ANTHROPIC_MODEL_NAMES[n]
    # An unknown Opus model: use the configured default.
    if n.startswith("claude-opus"):
        return ANTHROPIC_OPUS_MODEL
    return n

# --------------------------------------------------------------------------
# Proxy
# --------------------------------------------------------------------------

_proxy_cache = None
_proxy_lock = threading.Lock()


def _system_proxy():
    """Read the active macOS network service proxy, if any."""
    try:
        out = subprocess.run(
            ["networksetup", "-listallnetworkservices"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return None

    services = [s.strip().lstrip("* ") for s in out.splitlines()[1:] if s.strip()]
    for svc in services:
        for getter in ("-getsecurewebproxy", "-getwebproxy"):
            try:
                res = subprocess.run(
                    ["networksetup", getter, svc],
                    capture_output=True, text=True, timeout=10,
                ).stdout
            except Exception:
                continue
            lines = [l.strip() for l in res.splitlines()]
            if any(l.startswith("Enabled: Yes") for l in lines):
                server = port = None
                for line in lines:
                    if line.startswith("Server:"):
                        server = line.split(":", 1)[1].strip()
                    elif line.startswith("Port:"):
                        port = line.split(":", 1)[1].strip()
                if server and port:
                    return f"http://{server}:{port}"
    return None


def get_proxy():
    """Return an http proxy URL for outbound calls, or None."""
    global _proxy_cache
    with _proxy_lock:
        if _proxy_cache is not None:
            return _proxy_cache or None
        proxy = None
        for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            value = os.environ.get(var)
            if value:
                proxy = value
                break
        if proxy is None:
            proxy = _system_proxy()
        _proxy_cache = proxy or ""
        return _proxy_cache or None


# --------------------------------------------------------------------------
# Saved prompt presets
# --------------------------------------------------------------------------

_prompt_lock = threading.Lock()

DEFAULT_PRESETS = [
    {
        "id": "default_charsheet",
        "name": "3D 角色设定图（默认）",
        "scope": "charsheet",
        "content": (
            "3D 角色设定图，皮克斯动画风格，高品质 3D 渲染，UE5 引擎，辛烷渲染。"
            "画面包含人物的大幅动态姿势，以及正面、侧面和背面的三视图。"
            "如果是人物则在右侧展示 6 种不同面部表情：闭嘴、说话、欢呼、紧张、骄傲和惊讶。"
            "干净的浅灰色背景，柔和的影棚灯光，色彩鲜艳，织物和毛皮的纹理丰富，"
            "杰作，8k 分辨率，细节丰富。比例 16:9。"
        ),
    },
    {
        "id": "default_storyboard",
        "name": "分镜脚本（默认）",
        "scope": "storyboard",
        "content": (
            "你是一位专业的绘本分镜师。请为绘本的每一页编写详细分镜脚本，"
            "每镜包含：镜号、对应页码、画面描述、角色、情绪氛围，"
            "以及可直接用于 AI 绘图的中英文提示词。保持角色设定一致性，适配 16:9 画面。"
        ),
    },
    {
        "id": "default_frames",
        "name": "分镜图（默认）",
        "scope": "frames",
        "content": (
            "延续参考图中的角色形象与场景风格，生成绘本分镜画面。"
            "电影级构图，柔和影棚光，色彩鲜艳，8k 细节。比例 16:9。"
        ),
    },
    {
        "id": "default_video",
        "name": "视频（默认）",
        "scope": "video",
        "content": (
            "延续参考图中的角色形象与场景风格，生成绘本动画镜头。"
            "保留原画笔触与柔和上色，动作自然细腻（微动作、次级运动），"
            "镜头缓慢推进或平移，不夸张变形。柔和自然光，色彩明亮，"
            "绘本插画轻动画风格，16:9。"
        ),
    },
]


def load_saved_prompts():
    items = list(db.get(db.NS_SAVED_PROMPTS, "presets", []) or [])
    existing = {p.get("id") for p in items}
    for preset in DEFAULT_PRESETS:
        if preset.get("id") not in existing:
            items.append(dict(preset))
    return items


def save_saved_prompts(items):
    with _prompt_lock:
        db.put(db.NS_SAVED_PROMPTS, "presets", items)
    return items


# --------------------------------------------------------------------------
# Generated-image metadata (keeps prompts alive across server restarts)
# --------------------------------------------------------------------------

GENERATED_META_FILE = os.path.join(DATA_DIR, "generated_meta.json")
# Every book keeps its own metadata file, so the records of one book never
# bleed into another one.
GENERATED_META_DIR = os.path.join(DATA_DIR, "generated_meta")


def generated_meta_file(project_id=None):
    """The metadata file of one book (None = the old shared file)."""
    safe = _safe_project_id(project_id)
    if not safe:
        return GENERATED_META_FILE
    return os.path.join(GENERATED_META_DIR, f"{safe}.json")


def load_generated_meta(project_id=None):
    """Return {filename: {...}} metadata for previously generated images."""
    key = _safe_project_id(project_id)
    if not key:
        # The old shared file.
        key = "__shared__"
    return db.get(db.NS_GENERATED_META, key, {}) or {}


def save_generated_meta(meta, project_id=None):
    """Persist generation metadata (prompt, refs, size, model)."""
    key = _safe_project_id(project_id)
    if not key:
        key = "__shared__"
    db.put(db.NS_GENERATED_META, key, meta)
    return meta


def record_generated(item, project_id=None):
    """Store the metadata of one generated image and return the updated map.

    Several pictures can be generated at the same time, so the read and
    the write are done under one lock — otherwise one picture could
    overwrite the record of another one.
    """
    key = _safe_project_id(project_id) or "__shared__"
    with _GENERATED_META_LOCK:
        meta = db.get(db.NS_GENERATED_META, key, {}) or {}
        meta[item["file"]] = {
            "prompt": item.get("prompt", ""),
            "refs": item.get("refs", []),
            "model": item.get("model", ""),
            "size": item.get("size", ""),
            "task_id": item.get("task_id", ""),
            "project": project_id or "",
        }
        db.put(db.NS_GENERATED_META, key, meta)
    return meta


def forget_generated(file_name, project_id=None):
    """Drop one image from the metadata store."""
    meta = load_generated_meta(project_id)
    if meta.pop(file_name, None) is not None:
        save_generated_meta(meta, project_id)


# --------------------------------------------------------------------------
# Project session (workspaces + storyboard script survive a page refresh)
# --------------------------------------------------------------------------

SESSION_FILE = os.path.join(DATA_DIR, "session.json")
_session_lock = threading.Lock()

DEFAULT_SESSION = {
    "workspaces": [],   # dynamic workspaces for panels 2 and 4
    "ws_seq": 0,
    "storyboard": "",  # generated storyboard markdown
    "sb_prompt": "",   # the storyboard prompt the user typed
    "sb_refs": [],     # reference images for the storyboard script
    "sb_model": "",    # the model that writes the storyboard script
    "shotboard": None, # the storyboard sheet (images + rows)
    "shot_view": "table",  # 'table' | 'grid'
    "shot_cols": 3,        # cards per row in the grid view
    "shot_fields": None,   # which fields the grid view shows (None = all)
    "shot_columns": None,  # the columns of the script the sheet uses
    "pdf": None,       # {name, path} of the uploaded PDF
    "pages": [],       # list of rendered page dicts
}


def load_session(project_id=None):
    """Load the persisted project session.

    The data lives in the projects file now, one session per book; the old
    single `session.json` is still read the first time, so nothing is lost.
    """
    from . import project_service
    return project_service.load_session(project_id)


def save_session(data, project_id=None):
    """Persist the project session to disk (atomic replace)."""
    from . import project_service
    return project_service.save_session(data, project_id)
