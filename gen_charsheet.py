#!/usr/bin/env python3
"""
Generate 3D character design sheets (角色设定图) via an OpenAI-compatible image API.

Model: gpt-image-2
Endpoint: POST {BASE_URL}/images/generations   (async: returns task_id)
Poll:     GET  {BASE_URL}/tasks/{task_id}

Usage:
    ./gen_charsheet.py --ref ref.png --out out/ \
        --name "雪人" --desc "a friendly snowman with a red scarf"

    # multiple characters from one reference image
    ./gen_charsheet.py --ref ref.png --out out/ \
        --name "雪人" --desc "..." \
        --name "小熊" --desc "..." \
        --name "小女孩" --desc "..."
"""

import argparse
import base64
import json
import mimetypes
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

DEFAULT_BASE_URL = "https://api.apimart.ai/v1"
DEFAULT_MODEL = "gpt-image-2"

# The prompt template requested for a 3D character design sheet.
PROMPT_TEMPLATE = """3D character design sheet, Pixar animation style, high-quality 3D rendering, UE5 engine, Octane render. \
The image contains a large dynamic action pose of the character, plus front, side and back three-view turnarounds. \
{EXPRESSION_BLOCK}\
Clean light gray background, soft studio lighting, vivid colors, rich fabric and fur texture, masterpiece, 8k resolution, highly detailed. 16:9 ratio."""

# Six-expression sheet shown on the right side, for characters that have a face.
EXPRESSION_BLOCK = (
    "If the character has a face, on the right side show a display of 6 different "
    "facial expressions: closed mouth, speaking, cheering, nervous, proud and surprised. "
)

# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------


def load_env(path=".env"):
    """Minimal .env loader: KEY=VALUE lines, '#' comments, optional quotes."""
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


def find_proxy():
    """Return an http proxy URL, or None if the system has none configured."""
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(var)
        if value:
            return value
    # Ask macOS for the active network service proxy settings.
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
                for l in lines:
                    if l.startswith("Server:"):
                        server = l.split(":", 1)[1].strip()
                    elif l.startswith("Port:"):
                        port = l.split(":", 1)[1].strip()
                if server and port:
                    return f"http://{server}:{port}"
    return None


def request_json(url, payload=None, api_key=None, proxy=None, timeout=180):
    """Perform an HTTP request and return the decoded JSON body."""
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=headers,
                                 method="POST" if body else "GET")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy
        else urllib.request.ProxyHandler({})
    )
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def to_data_uri(path):
    """Encode a local image as a data: URI for the API."""
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as fh:
        return f"data:{mime};base64,{base64.b64encode(fh.read()).decode()}"


# --------------------------------------------------------------------------
# Core flow
# --------------------------------------------------------------------------


def build_prompt(name, desc, expressions=True):
    block = EXPRESSION_BLOCK if expressions else ""
    who = name or "the character"
    if desc and desc.strip() and desc.strip() != who:
        who = f"{who} ({desc.strip()})"
    lead = f"Character: {who}. "
    return lead + PROMPT_TEMPLATE.format(EXPRESSION_BLOCK=block)


def generate(reference, prompt, out_dir, base_url, model, api_key,
             size="16:9", proxy=None, timeout=600, poll_interval=5):
    """Submit one generation job, poll it, and download the result."""
    os.makedirs(out_dir, exist_ok=True)

    payload = {
        "model": model,
        "prompt": prompt,
        "n": 1,
        "size": size,
    }
    if reference:
        payload["image_urls"] = [
            reference if reference.startswith(("http://", "https://", "data:"))
            else to_data_uri(reference)
        ]

    resp = request_json(f"{base_url}/images/generations", payload, api_key, proxy)
    if "error" in resp:
        raise RuntimeError(f"submit failed: {resp['error'].get('message')}")

    task_id = resp["data"][0]["task_id"]
    print(f"  task {task_id} submitted", flush=True)

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(poll_interval)
        res = request_json(f"{base_url}/tasks/{task_id}", None, api_key, proxy)
        data = res.get("data", {})
        status = data.get("status")
        if status == "completed":
            images = data.get("result", {}).get("images", [])
            if not images:
                raise RuntimeError(f"task {task_id} completed but returned no images")
            url = images[0]["url"][0]
            return download(url, out_dir, proxy)
        if status in ("failed", "error", "cancelled"):
            raise RuntimeError(f"task {task_id} {status}: {data.get('error')}")

    raise TimeoutError(f"task {task_id} did not finish within {timeout}s")


def download(url, out_dir, proxy=None):
    """Download the generated image URL into out_dir and return the path."""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy
        else urllib.request.ProxyHandler({})
    )
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with opener.open(req, timeout=300) as resp:
        blob = resp.read()
    path = os.path.join(out_dir, "image.png")
    base, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(path):
        path = f"{base}_{n}{ext}"
        n += 1
    with open(path, "wb") as fh:
        fh.write(blob)
    return path


def main():
    ap = argparse.ArgumentParser(description="Generate 3D character design sheets.")
    ap.add_argument("--ref", help="reference image (local path or http(s) URL)")
    ap.add_argument("--out", default="charsheets", help="output directory")
    ap.add_argument("--name", action="append", default=[],
                    help="character name, repeatable; pairs with --desc")
    ap.add_argument("--desc", action="append", default=[],
                    help="character description, repeatable; pairs with --name")
    ap.add_argument("--prompt", help="full custom prompt (overrides the template)")
    ap.add_argument("--size", default="16:9")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--no-expressions", action="store_true",
                    help="omit the 6-expression sheet block")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()

    env = load_env(".env")
    api_key = args.api_key or env.get("API_KEY") or env.get("OPENAI_API_KEY") or env.get("Gpt-2")
    if not api_key:
        sys.exit("error: no API key found (pass --api-key or add API_KEY= to .env)")
    base_url = args.base_url or env.get("BASE_URL") or env.get("API_BASE") or DEFAULT_BASE_URL
    model = args.model or env.get("MODEL") or DEFAULT_MODEL

    proxy = find_proxy()

    reference = None
    if args.ref:
        if args.ref.startswith("http://") or args.ref.startswith("https://"):
            reference = args.ref
        else:
            # Pass the local path; to_data_uri() is applied inside generate().
            reference = args.ref

    # Build the list of (name, desc) jobs.
    jobs = []
    for i, name in enumerate(args.name):
        desc = args.desc[i] if i < len(args.desc) else ""
        jobs.append((name, desc))

    if not jobs:
        prompt = args.prompt or build_prompt("", "", not args.no_expressions)
        jobs = [("", "")]

    print(f"model: {model}")
    print(f"reference: {args.ref or '(none)'}")
    print(f"jobs: {len(jobs)}\n")

    for idx, (name, desc) in enumerate(jobs, 1):
        label = name or f"character_{idx}"
        print(f"[{idx}/{len(jobs)}] {label}")
        if args.prompt:
            prompt = args.prompt
        else:
            prompt = build_prompt(label, desc, not args.no_expressions)
        try:
            path = generate(reference, prompt, os.path.join(args.out, label),
                            base_url, model, api_key, args.size, proxy,
                            args.timeout)
            print(f"  -> {path}\n", flush=True)
        except Exception as exc:
            print(f"  !! failed: {exc}\n", flush=True)

    print("done.")


if __name__ == "__main__":
    main()
