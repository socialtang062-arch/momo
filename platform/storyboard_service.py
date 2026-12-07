"""Storyboard script generation.

The script is written by a *vision* model: the picture-book pages are sent
along with the text, so every frame is described from what is really drawn
on the page instead of being guessed from the text alone.
"""

import os

from . import config
from .apiclient import APIError
from .image_service import chat, chat_anthropic, vision_describe_many
from .pdf_service import extract_text, page_images

DEFAULT_STORYBOARD_PROMPT = """你是一位专业的绘本分镜师（storyboard artist）。

请阅读下面这本绘本的每一页内容，为每一页/每一个画面编写详细的分镜脚本。

对每一个镜头，请输出以下字段（顺序不要变，字段名不要改）：

| 编号 | 时长 | 角色微动作 | 对白台词 | 画面 | 旁白（陈述语）| 音效与配音 | 人物情绪 | 备注 |
|---|---|---|---|---|---|---|---|---|

字段说明：
- 编号：镜号，如 01、02、03。
- 时长：这一镜的预估时长，如 4s、6s。
- 角色微动作：画面中角色的细微动作与身体细节（如重心、惯性、衣物摆动）。
- 对白台词：绘本里角色说的原话（保留原文，英文就写英文）；没有对白就写"无"。
- 画面：中文，具体说明角色、动作、表情、环境、光线、景别和构图，一句话把这一镜说清楚。
- 旁白（陈述语）：旁白或叙述文字；没有就写"无"。
- 音效与配音：环境音效、音乐、配音演员建议；没有就写"无"。
- 人物情绪：画面中人物的情绪，如"Josh：兴奋自豪；Lily：怀疑不满"。
- 备注：这一镜的制作备注，如与前后镜的衔接、需要注意的连续性、素材或配音的额外说明；没有就写"无"。

另外每个镜头还需要：
- 建议的英文生成提示词（供 AI 绘图模型使用，要写出风格：3D Pixar style 等；需要描述角色时，请说明沿用参考图中的角色形象）

请严格保持角色设定的一致性（外貌、服饰、颜色），并让提示词适合 16:9 画面。

最后额外给出一份"角色清单"，概括全书出现的主要角色及其外貌特征。

输出格式：使用 Markdown 表格，第一行就是上面的表头。每个镜头占一行。"""

# Used when the user also uploaded reference images: the vision model reads
# the pictures, the script model writes the script from what it saw.
REF_DESCRIPTION_PROMPT = """请仔细看这几张参考图，并用中文描述它们。

对每张图分别说明：
1. 画面内容：人物、动作、表情、环境、光线、构图。
2. 风格：画风、材质、色彩倾向（例如 3D 皮克斯风格、水彩、扁平插画）。
3. 如果图中出现了角色，请详细描述其外貌特征（发型、脸型、服饰、颜色、身材比例），后续要用它来保持角色一致性。
4. 如果图中是一张分镜表格或脚本，请把表格里的文字内容原样抄录出来。

按"参考图 1 / 参考图 2 …"逐张描述，最后用一行总结这些参考图给出的统一要求（例如角色设定、画风、比例）。

只输出描述文字，不要输出 Markdown 表格，也不要写其它内容。"""


def _ref_paths(refs, project_id=None):
    """Resolve reference-image names to absolute paths on disk."""
    paths = []
    for ref in refs or []:
        if not isinstance(ref, str) or not ref.strip():
            continue
        name = os.path.basename(ref.strip())
        # The folder of this book first, then the shared one.
        for folder in (config.project_script_refs_dir(project_id),
                       config.SCRIPT_REFS_DIR):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                paths.append(path)
                break
    return paths


def describe_refs(refs, project_id=None):
    """Use the vision model to describe the uploaded reference images.

    Returns a markdown description (or an empty string when there are no
    usable images).
    """
    paths = _ref_paths(refs, project_id)
    if not paths:
        return ""
    try:
        return vision_describe_many(paths, REF_DESCRIPTION_PROMPT)
    except APIError:
        # A failed description must not kill the whole generation; the
        # script is still generated from the PDF text alone.
        return ""
    except FileNotFoundError:
        return ""


def _model_route(model):
    """Return (model, api_key, base_url) for the given script model."""
    if model and model.startswith("deepseek"):
        return model, config.DEEPSEEK_KEY, config.DEEPSEEK_BASE
    return (model or config.STORYBOARD_MODEL,
            config.APIMART_KEY, config.APIMART_BASE)


def _uses_native_anthropic(model):
    """True when the model must be called through Anthropic's own API.

    That is the case when an Anthropic key is configured *and* the user
    picked a Claude model.  Otherwise the Claude models are called
    through the Apimart gateway, which speaks the OpenAI format.
    """
    return bool(config.ANTHROPIC_KEY) and config.is_anthropic_model(model)


def _stitch_data_uri(path):
    """Read a stitched picture and hand it to the model as a data URI.

    The picture is scaled down first: a book that is stitched back
    together is one very tall image, and the raw PNG would be too big
    for the request.
    """
    import base64
    import io
    try:
        from PIL import Image
    except ImportError:
        with open(path, "rb") as fh:
            return "data:image/png;base64," + base64.b64encode(
                fh.read()).decode()
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            # Keep the whole picture, but bring it down to a sane size.
            scale = min(1.0, 1600.0 / max(im.width, 1),
                        4000.0 / max(im.height, 1))
            if scale < 1.0:
                im = im.resize(
                    (max(1, int(im.width * scale)),
                     max(1, int(im.height * scale))),
                    Image.LANCZOS,
                )
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
            blob = buf.getvalue()
        return "data:image/jpeg;base64," + base64.b64encode(blob).decode()
    except Exception:
        with open(path, "rb") as fh:
            return "data:image/png;base64," + base64.b64encode(
                fh.read()).decode()


def build_storyboard(pdf_path, extra_prompt="", model=None, api_key=None,
                     base_url=None, refs=None, with_images=True,
                     project_id=None, stitch_path=None, max_tokens=None,
                     thinking=None):
    """Generate a storyboard script from a PDF.

    When the chosen model can read images, every page of the book is
    attached to the request so the descriptions match the illustrations.

    `stitch_path` is the picture the user stitched together in step 1.
    When it is given, that ONE picture is sent instead of the separate
    PDF pages, so the script is written from the joined picture.

    `max_tokens` is how much the model may write; `thinking` says how
    much it should think before it starts.  Both matter for the models
    that reason (Claude Opus and friends): they spend part of the
    budget on thinking, so a small budget leaves nothing for the script.
    """
    pages = extract_text(pdf_path)
    if not pages:
        raise APIError("PDF has no extractable text")

    model, api_key, base_url = _model_route(model)
    if api_key is None:
        api_key, base_url = _model_route(None)
    use_images = with_images and config.is_vision_model(model)

    blocks = []
    for i, text in enumerate(pages, 1):
        body = text if text.strip() else "（本页无文字，纯画面）"
        blocks.append(f"### 第 {i} 页\n{body}")

    instruction = (extra_prompt or "").strip() or DEFAULT_STORYBOARD_PROMPT

    ref_description = describe_refs(refs, project_id) if refs else ""
    parts = []
    if ref_description.strip():
        parts += [
            instruction,
            "",
            "---",
            "以下是用户提供的参考图的描述（请严格沿用其中的角色设定、画风和构图要求）：",
            "",
            ref_description.strip(),
        ]
    else:
        parts.append(instruction)
    parts += [
        "",
        "---",
        "以下是绘本全文（按页）：",
        "",
        "\n\n".join(blocks),
    ]

    # The picture that goes with the text: either the one the user
    # stitched together, or the pages of the PDF.
    image_uris = []
    if use_images:
        if stitch_path:
            image_uris = [_stitch_data_uri(stitch_path)]
            parts += [
                "",
                "---",
                "上面是绘本全文（按页）。下面附上的是用户把绘本页面**拼接成的一整张图片**"
                "（页面按顺序从上到下拼在一起）。请以这张拼接图为准来写「画面」「角色微动作」："
                "人物的站位、姿态、表情、道具、背景、光线都要和图里一致，"
                "并按页面顺序逐页写出分镜，不要凭空想象或改写画面。",
            ]
        else:
            image_uris = page_images(pdf_path)
            parts += [
                "",
                "---",
                "上面按页给出的是绘本文字。下面按顺序附上的是绘本每一页的插图（图片与文字一一对应，"
                "第一张图对应第 1 页）。请**以插图为准**来写「画面」「角色微动作」："
                "人物的站位、姿态、表情、道具、背景、光线都要和图里一致，不要凭空想象或改写画面。",
            ]

    text = "\n".join(parts)

    if use_images and image_uris:
        content = [{"type": "text", "text": text}]
        for uri in image_uris:
            content.append({"type": "image_url", "image_url": {"url": uri}})
        messages = [
            {"role": "system",
             "content": "你是一名资深绘本分镜师，输出结构化的 Markdown 分镜脚本。"},
            {"role": "user", "content": content},
        ]
    else:
        messages = [
            {"role": "system",
             "content": "你是一名资深绘本分镜师，输出结构化的 Markdown 分镜脚本。"},
            {"role": "user", "content": text},
        ]

    # How much the model may write, and how much it should think first.
    # The reasoning models (Claude Opus and friends) spend a big part of
    # the budget on thinking, so the limit has to be generous.
    if not max_tokens or int(max_tokens) <= 0:
        max_tokens = config.STORYBOARD_MAX_TOKENS
    else:
        max_tokens = int(max_tokens)
    thinking = config.thinking_payload(model, thinking)

    # Claude Opus can be served by Anthropic directly, or through the
    # Apimart gateway that speaks the OpenAI format.
    if _uses_native_anthropic(model):
        return chat_anthropic(messages,
                              model=config.anthropic_model_name(model),
                              api_key=config.ANTHROPIC_KEY,
                              base_url=config.ANTHROPIC_BASE,
                              temperature=0.7, max_tokens=max_tokens,
                              extra_payload=thinking,
                              require_content=True)

    return chat(messages, model=model, api_key=api_key, base_url=base_url,
                temperature=0.7, max_tokens=max_tokens, stream=True,
                extra_payload=thinking, require_content=True)
