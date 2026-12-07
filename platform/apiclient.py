"""Thin OpenAI-compatible HTTP client with proxy support."""

import json
import time
import urllib.error
import urllib.request
import uuid


class APIError(Exception):
    pass


# Transient network failures are common on the upstream proxy; retry a few times.
RETRY_STATUS = (429, 500, 502, 503, 504)
RETRY_EXCEPTIONS = (
    urllib.error.URLError,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    TimeoutError,
    OSError,
)


def _opener(proxy):
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler)


def _sleep_backoff(attempt):
    """Exponential backoff with a small jitter."""
    delay = min(2 ** attempt, 20) + (attempt % 3) * 0.4
    time.sleep(delay)


def _request(url, data, headers, method, proxy, timeout, attempts=4):
    """Perform an HTTP request, retrying transient failures."""
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with _opener(proxy).open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            last = APIError(f"HTTP {exc.code}: {detail[:800]}")
            if exc.code in RETRY_STATUS and attempt < attempts - 1:
                _sleep_backoff(attempt)
                continue
            raise last from None
        except RETRY_EXCEPTIONS as exc:
            last = APIError(f"network error: {exc}")
            if attempt < attempts - 1:
                _sleep_backoff(attempt)
                continue
            raise last from None
    raise last


def post_json(url, payload, api_key, proxy=None, timeout=300,
              extra_headers=None, stream=False):
    """POST JSON and return the decoded response body.

    The endpoint may answer with either plain JSON or an SSE stream; both are
    normalised to a dict by _parse_json().
    """
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8")
    body = _request(url, data, headers, "POST", proxy, timeout)
    return _parse_json(body)


def get_json(url, api_key, proxy=None, timeout=120):
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    body = _request(url, None, headers, "GET", proxy, timeout)
    return _parse_json(body)


def download(url, proxy=None, timeout=300):
    """Download a binary blob to a bytes buffer."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with _opener(proxy).open(req, timeout=timeout) as resp:
        return resp.read()


def _multipart_body(fields, file_field, filename, content, content_type):
    """Build a multipart/form-data body.

    fields: dict of plain text fields.  file_field: the name of the file
    part.  The boundary is generated here, so the caller must not set the
    Content-Type header itself.
    """
    boundary = "----apimart" + uuid.uuid4().hex
    out = bytearray()
    for name, value in (fields or {}).items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += f"{value}\r\n".encode()
    out += f"--{boundary}\r\n".encode()
    out += (f'Content-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\n').encode()
    out += f"Content-Type: {content_type}\r\n\r\n".encode()
    out += content
    out += f"\r\n--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def post_multipart(url, file_field, filename, content, api_key, proxy=None,
                   timeout=300, fields=None, content_type=None, attempts=4):
    """POST a file as multipart/form-data and return the decoded body.

    The gateway answers with an error object on a bad request, so the
    body of an error is read as well and turned into an APIError.
    Transient network failures are retried, like the other calls do.
    """
    body, boundary_type = _multipart_body(
        fields, file_field, filename, content,
        content_type or "application/octet-stream")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": boundary_type,
        "Accept": "application/json",
    }
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
        try:
            with _opener(proxy).open(req, timeout=timeout) as resp:
                return _parse_json(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(detail)
                message = ((parsed.get("error") or {}).get("message")
                           or detail[:400])
            except Exception:
                message = detail[:400]
            raise APIError(f"HTTP {exc.code}: {message}") from None
        except RETRY_EXCEPTIONS as exc:
            last = exc
            if attempt < attempts - 1:
                _sleep_backoff(attempt)
                continue
            break
    raise APIError(f"network error: {last}")


def _parse_json(body):
    body = body.strip()
    if not body:
        raise APIError("empty response")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    # Server-sent events: keep only data: lines.
    chunks = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if payload and payload != "[DONE]":
                try:
                    chunks.append(json.loads(payload))
                except json.JSONDecodeError:
                    continue
    if chunks:
        merged = {"choices": [{"message": {"content": "",
                                          "reasoning_content": ""},
                               "finish_reason": None}]}
        for chunk in chunks:
            # The last chunk carries the token usage.
            if chunk.get("usage"):
                merged["usage"] = chunk["usage"]
            for choice in chunk.get("choices", []):
                delta = choice.get("delta") or {}
                merged["choices"][0]["message"]["content"] += delta.get("content") or ""
                if delta.get("reasoning_content"):
                    merged["choices"][0]["message"]["reasoning_content"] += delta["reasoning_content"]
                if choice.get("finish_reason"):
                    merged["choices"][0]["finish_reason"] = choice["finish_reason"]
        return merged
    raise APIError(f"unexpected response: {body[:400]}")
