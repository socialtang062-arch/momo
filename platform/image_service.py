"""Image generation (gpt-image-2) and text/vision model calls."""

import base64
import io
import json
import mimetypes
import os
import threading
import time
import uuid

from . import config
from .apiclient import APIError, _request, download, get_json, post_json

# The reference pictures are sent to the model as data URIs.  A full-size
# PNG is several megabytes, and uploading a 9 MB request through the proxy
# takes longer than the model needs to draw the picture.  So the pictures
# are scaled down and saved as JPEG before they are sent.
REF_MAX_EDGE = 1024       # the longest side of a reference picture
REF_JPEG_QUALITY = 85


def _data_uri(path):
    """Read a picture and hand it over as a data URI.

    The picture is scaled down and turned into JPEG first: the model only
    needs to recognise the shapes and the colours, and a small JPEG is
    uploaded in a fraction of the time a big PNG takes.
    """
    try:
        from PIL import Image
    except ImportError:
        # No picture library: send the file as it is.
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            return f"data:{mime};base64,{base64.b64encode(fh.read()).decode()}"

    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            # Only shrink; a small picture is kept as it is.
            longest = max(im.width, im.height)
            if longest > REF_MAX_EDGE:
                scale = REF_MAX_EDGE / longest
                im = im.resize(
                    (max(1, int(im.width * scale)),
                     max(1, int(im.height * scale))),
                    Image.LANCZOS,
                )
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=REF_JPEG_QUALITY, optimize=True)
            blob = buf.getvalue()
        return "data:image/jpeg;base64," + base64.b64encode(blob).decode()
    except Exception:
        # A picture that cannot be read is sent as it is — the model may
        # still understand it.
        mime = mimetypes.guess_type(path)[0] or "image/png"
        with open(path, "rb") as fh:
            return f"data:{mime};base64,{base64.b64encode(fh.read()).decode()}"


def _resolve_image(image_ref, project_id=None):
    """Turn a local filename or absolute path into an API-ready value."""
    if image_ref.startswith(("http://", "https://", "data:")):
        return image_ref
    candidates = [
        image_ref,
        os.path.join(config.project_generated_dir(project_id), image_ref),
        os.path.join(config.project_pages_dir(project_id), image_ref),
        os.path.join(config.project_montages_dir(project_id), image_ref),
        os.path.join(config.project_uploads_dir(project_id), image_ref),
        os.path.join(config.project_script_refs_dir(project_id), image_ref),
        os.path.join(config.GENERATED_DIR, image_ref),
        os.path.join(config.PAGES_DIR, image_ref),
        os.path.join(config.MONTAGE_DIR, image_ref),
        os.path.join(config.UPLOAD_DIR, image_ref),
        os.path.join(config.SCRIPT_REFS_DIR, image_ref),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return _data_uri(cand)
    raise FileNotFoundError(f"image not found: {image_ref}")


def _upload_in_background(path, project_id=None):
    """Send a picture to the object storage without making anyone wait.

    The upload takes a few seconds, and the picture is already on the
    disk — so it can happen while the next picture is being made.
    """
    def work():
        try:
            from . import storage_service
            storage_service.upload(path, project_id)
        except Exception:
            pass

    try:
        threading.Thread(target=work, daemon=True).start()
    except Exception:
        work()


def generate_image(prompt, refs=None, size="16:9", model=None,
                   out_dir=None, label=None, project_id=None):
    """Submit one image generation job, poll it and download the result.

    refs: list of reference image filenames or URLs.
    Returns a dict with the saved path and metadata.
    """
    model = model or config.IMAGE_MODEL
    out_dir = out_dir or config.GENERATED_DIR
    os.makedirs(out_dir, exist_ok=True)
    proxy = config.get_proxy()

    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "size": size,
    }
    if refs:
        payload["image_urls"] = [_resolve_image(r, project_id) for r in refs]

    resp = post_json(f"{config.APIMART_BASE}/images/generations", payload,
                     config.APIMART_KEY, proxy)
    if "error" in resp:
        raise APIError(resp["error"].get("message", "generation rejected"))

    tasks = resp.get("data") or []
    if not tasks:
        raise APIError(f"no task id returned: {str(resp)[:300]}")
    task_id = tasks[0].get("task_id")
    if not task_id:
        raise APIError(f"no task id returned: {str(resp)[:300]}")

    deadline = time.time() + 600
    # The task needs about 20 seconds, so the first checks are close
    # together and then the waits grow — a fixed interval either wastes
    # time at the end or hammers the API while nothing is happening.
    wait = 2
    while time.time() < deadline:
        time.sleep(wait)
        wait = min(wait * 1.5, 8)
        res = get_json(f"{config.APIMART_BASE}/tasks/{task_id}",
                       config.APIMART_KEY, proxy)
        data = res.get("data") or {}
        status = data.get("status")
        if status == "completed":
            images = (data.get("result") or {}).get("images") or []
            if not images:
                raise APIError("task completed without images")
            url = images[0]["url"][0]
            blob = download(url, proxy)
            stem = label or f"{uuid.uuid4().hex[:8]}"
            name = f"{stem}.png"
            path = os.path.join(out_dir, name)
            with open(path, "wb") as fh:
                fh.write(blob)
            # The picture also goes to the object storage, so the server
            # disk does not fill up with generated images.  That upload
            # takes a few seconds, so it happens in the background: the
            # user should not wait for it.
            _upload_in_background(path, project_id)
            return {
                "file": name,
                "path": path,
                "url": f"/files/generated/{name}",
                "task_id": task_id,
                "prompt": prompt,
                "refs": refs or [],
                "model": model,
                "size": size,
            }
        if status in ("failed", "error", "cancelled", "expired"):
            raise APIError(f"task {task_id} {status}: {data.get('error')}")

    raise APIError(f"task {task_id} timed out")


def chat(messages, model=None, api_key=None, base_url=None, temperature=0.8,
         max_tokens=4000, stream=True, extra_payload=None,
         require_content=False):
    """Call an OpenAI-compatible chat completion endpoint.

    `extra_payload` adds fields to the request (for example the setting
    that controls how much a reasoning model thinks).

    When `require_content` is set, an empty answer is an error.  A
    reasoning model can spend its whole token budget on thinking and then
    stop — the request "succeeds", but nothing was written.  That is
    worth reporting instead of quietly returning nothing.
    """
    model = model or config.DEEPSEEK_MODEL
    api_key = api_key or config.DEEPSEEK_KEY
    base_url = base_url or config.DEEPSEEK_BASE
    if not api_key:
        raise APIError("no API key configured for the text model")

    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if extra_payload:
        payload.update(extra_payload)
    proxy = config.get_proxy()
    try:
        raw = post_json(f"{base_url}/chat/completions", payload, api_key, proxy,
                        timeout=300, stream=stream)
    except APIError as exc:
        # Not every gateway knows the "thinking" / "reasoning_effort"
        # field.  When it refuses the request because of that, the
        # script is still written — only the thinking setting is lost.
        if extra_payload and _is_unknown_field_error(exc):
            payload.pop("thinking", None)
            payload.pop("reasoning_effort", None)
            raw = post_json(f"{base_url}/chat/completions", payload, api_key,
                            proxy, timeout=300, stream=stream)
        else:
            raise
    if isinstance(raw, dict):
        choices = raw.get("choices") or []
        if choices:
            msg = choices[0].get("message") or {}
            text = msg.get("content") or ""
            if require_content and not text.strip():
                raise APIError(_empty_answer_message(model, choices[0], raw))
            return text
    return str(raw)


def _is_unknown_field_error(exc):
    """True when the gateway refused a field it does not know.

    This covers both "unknown field" and "you may not set this field"
    (the gateway manages some fields itself).
    """
    text = str(exc).lower()
    mentions = ("thinking" in text or "reasoning_effort" in text)
    if not mentions:
        return False
    return ("unknown" in text or "unsupported" in text
            or "not supported" in text or "invalid" in text
            or "unexpected" in text or "managed by" in text
            or "can be selected" in text or "must be" in text)


def _empty_answer_message(model, choice, raw):
    """Explain why the model answered with nothing.

    The usual reason is that the model used up the whole token budget
    on thinking, so there was no room left for the answer.
    """
    finish = choice.get("finish_reason")
    usage = raw.get("usage") or {}
    spent = usage.get("completion_tokens")
    if finish == "length":
        return (f"{model} 没有写出内容：推理过程用完了 {spent or ''} "
                f"token 的额度上限，输出被截断。请把「最大 token 数」调大"
                f"（当前 {spent or '?'}），或把「思考强度」调低。")
    if finish:
        return f"{model} 没有写出内容（结束原因：{finish}）。"
    return (f"{model} 没有写出内容。可能是推理过程用完了 token 额度"
            f"（已用 {spent or '未知'}），请调大「最大 token 数」"
            f"或把「思考强度」调低。")


def chat_anthropic(messages, model=None, api_key=None, base_url=None,
                   temperature=0.8, max_tokens=4000, extra_payload=None,
                   require_content=False):
    """Call Anthropic's own Messages API.

    Anthropic uses its own format: the pictures are given as base64
    blocks and the answer comes back in a list of content blocks.
    """
    api_key = api_key or config.ANTHROPIC_KEY
    base_url = (base_url or config.ANTHROPIC_BASE).rstrip("/")
    model = model or config.ANTHROPIC_OPUS_MODEL
    if not api_key:
        raise APIError("no Anthropic API key configured")

    # Anthropic wants the system text outside of the messages list.
    system = ""
    chat_messages = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "system":
            if isinstance(content, str):
                system += content
            continue
        if isinstance(content, str):
            chat_messages.append({"role": role, "content": content})
            continue
        # The content is a list of blocks: text and pictures.
        blocks = []
        for part in content:
            kind = part.get("type")
            if kind == "text":
                blocks.append({"type": "text", "text": part.get("text", "")})
            elif kind == "image_url":
                url = (part.get("image_url") or {}).get("url", "")
                blocks.append(_anthropic_image_block(url))
        chat_messages.append({"role": role, "content": blocks})

    payload = {
        "model": model,
        "messages": chat_messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if system:
        payload["system"] = system
    if extra_payload:
        payload.update(extra_payload)

    proxy = config.get_proxy()
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    data = json.dumps(payload).encode("utf-8")
    body = _request(f"{base_url}/messages", data, headers, "POST", proxy, 600)
    parsed = json.loads(body)
    parts = []
    for block in parsed.get("content") or []:
        if block.get("type") == "text":
            parts.append(block.get("text") or "")
    text = "".join(parts)
    if require_content and not text.strip():
        stop = parsed.get("stop_reason")
        usage = parsed.get("usage") or {}
        raise APIError(
            f"{model} 没有写出内容（结束原因：{stop or '未知'}，"
            f"已用 {usage.get('output_tokens', '未知')} token）。"
            f"可能是推理过程用完了额度，请调大「最大 token 数」"
            f"或把「思考强度」调低。")
    return text


def _anthropic_image_block(url):
    """Turn a data URI or an http URL into an Anthropic image block."""
    if url.startswith("data:"):
        header, _, blob = url.partition(",")
        mime = header[5:].split(";")[0] or "image/png"
        data = base64.b64decode(blob)
    else:
        data = download(url, config.get_proxy())
        mime = mimetypes.guess_type(url.split("?")[0])[0] or "image/png"
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": mime,
            "data": base64.b64encode(data).decode(),
        },
    }


def vision_describe(image_ref, prompt, model=None):
    """Describe an image with a vision-capable model."""
    model = model or config.VISION_MODEL
    url = _resolve_image(image_ref)
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": url}},
        ],
    }]
    return chat(messages, model=model, api_key=config.APIMART_KEY,
                base_url=config.APIMART_BASE, temperature=0.2, max_tokens=1500,
                stream=True)


def vision_describe_many(image_refs, prompt, model=None, max_tokens=2500):
    """Describe several images in one vision call.

    Returns the model's text.  Used by the storyboard step to read the
    reference pictures the user uploaded.
    """
    model = model or config.VISION_MODEL
    content = [{"type": "text", "text": prompt}]
    for ref in image_refs or []:
        content.append({"type": "image_url",
                        "image_url": {"url": _resolve_image(ref)}})
    if len(content) == 1:
        return ""
    messages = [{"role": "user", "content": content}]
    return chat(messages, model=model, api_key=config.APIMART_KEY,
                base_url=config.APIMART_BASE, temperature=0.2,
                max_tokens=max_tokens, stream=True)
