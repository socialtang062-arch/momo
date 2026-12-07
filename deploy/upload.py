#!/usr/bin/env python3
"""把本机的媒体文件传到服务器，可断点续传。

用法：
    python3 deploy/upload.py            # 传所有还没传的文件
    python3 deploy/upload.py --check    # 只看进度

为什么不用 rsync：
    macOS 自带 openrsync（2.6.9），服务器是 rsync 3.2.7，
    走 SSH 跳板时协议协商失败（unexpected end of file）。

为什么不用 tar 整包传：
    3.2GB 中途断线就要全部重来。这个脚本按文件记进度，
    断了重跑会跳过已经传好的。

实测：本机上行 ~0.8 MB/s（并行也不快，是本机带宽限制），
3.2GB 大约要 70 分钟。
"""

import argparse
import json
import os
import posixpath
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.environ.get("TARGET", "hkprod")
REMOTE_ROOT = "/var/lib/huiben/workspace"
MANIFEST = "/tmp/upload-manifest.json"

# 本机的哪些文件夹要传（相对 platform/workspace）
FOLDERS = ["pages", "generated", "uploads", "montages",
           "script_refs", "videos", "video_refs", "video_frames"]


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def remote_manifest():
    """服务器上已经有的文件：相对路径 -> 大小。"""
    r = sh(f"ssh {TARGET} 'cat {MANIFEST} 2>/dev/null'")
    if r.returncode != 0 or not r.stdout.strip():
        return {}
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return {}


def local_files():
    """本机所有要传的文件：相对路径 -> 大小。"""
    out = {}
    base = os.path.join(ROOT, "platform", "workspace")
    for folder in FOLDERS:
        top = os.path.join(base, folder)
        if not os.path.isdir(top):
            continue
        for dirpath, _dirnames, filenames in os.walk(top):
            for name in filenames:
                full = os.path.join(dirpath, name)
                if not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, base)
                try:
                    out[rel] = os.path.getsize(full)
                except OSError:
                    pass
    return out


def send_one(rel):
    """传一个文件。返回 True 表示成功。"""
    local = os.path.join(ROOT, "platform", "workspace", rel)
    remote = posixpath.join(REMOTE_ROOT, rel)
    remote_dir = posixpath.dirname(remote)
    # ⚠️ tar 里只有文件名本身（没有目录前缀，因为用了 -C dirname），
    #    所以解压时必须直接落到 remote_dir（文件所在的完整目录），
    #    不能落到它的上一级 —— 否则会丢掉项目那一层目录。
    cmd = (
        f"tar -cf - -C {os.path.dirname(local)!r} {os.path.basename(local)!r} "
        f"| ssh {TARGET} "
        f"'sudo mkdir -p {remote_dir!r} && "
        f"sudo tar -xf - -C {remote_dir!r} && "
        f"sudo chown -R huiben:huiben {REMOTE_ROOT}'"
    )
    r = sh(cmd)
    if r.returncode != 0:
        print(f"  ! 失败 {rel}: {r.stderr.strip()[:120]}")
        return False
    # 传完核对一下大小，对不上就当失败（下次重传）
    check = sh(f"ssh {TARGET} 'stat -c %s {remote!r} 2>/dev/null'")
    want = os.path.getsize(local)
    if check.stdout.strip() != str(want):
        print(f"  ! 大小不对 {rel}: "
              f"远端 {check.stdout.strip() or '空'} != 本地 {want}")
        return False
    return True


def save_manifest(manifest):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(manifest, fh)
        path = fh.name
    sh(["scp", path, f"{TARGET}:{MANIFEST}"])
    try:
        os.unlink(path)
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    print(f"目标服务器：{TARGET}  ({REMOTE_ROOT})")
    files = local_files()
    done = remote_manifest()

    todo = [(rel, size) for rel, size in sorted(files.items())
            if done.get(rel) != size]

    total = sum(files.values())
    sent = sum(s for r, s in files.items() if done.get(r) == s)
    print(f"本地共 {len(files)} 个文件，{total/1048576:.0f} MB")
    print(f"服务器已有 {len(files)-len(todo)} 个，{sent/1048576:.0f} MB")
    print(f"要传 {len(todo)} 个，{sum(s for _, s in todo)/1048576:.0f} MB")
    if args.check:
        return 0
    if not todo:
        print("全部传完了。")
        return 0

    manifest = dict(done)
    ok = 0
    fail = []
    with ThreadPoolExecutor(args.workers) as ex:
        futs = {}
        for rel, size in todo:
            futs[ex.submit(send_one, rel)] = (rel, size)
        for i, fut in enumerate(futs, 1):
            rel, size = futs[fut]
            try:
                good = fut.result()
            except Exception as exc:
                good = False
                print(f"  ! 异常 {rel}: {exc}")
            if good:
                manifest[rel] = size
                ok += 1
            else:
                fail.append(rel)
            if i % 20 == 0 or i == len(todo):
                mb = sum(s for _, s in todo[:i]) / 1048576
                print(f"  [{i}/{len(todo)}] 累计 {mb:.0f} MB", flush=True)
                save_manifest(manifest)

    print(f"\n传完 {ok} 个，失败 {len(fail)} 个")
    if fail:
        print("失败的（重跑本脚本会再试）：")
        for rel in fail[:10]:
            print("   ", rel)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
