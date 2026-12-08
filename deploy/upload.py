#!/usr/bin/env python3
"""把本机的媒体文件传到服务器，可断点续传。

用法：
    python3 deploy/upload.py            # 传所有还没传的文件
    python3 deploy/upload.py --check    # 只看进度

为什么不用 rsync：
    macOS 自带 openrsync（2.6.9），服务器是 rsync 3.2.7，
    走 SSH 跳板时协议协商失败（unexpected end of file）。

为什么分批传，不是一个文件一个连接：
    之前每个文件开一条 SSH（要经过跳板做两次握手），
    1032 个文件 = 1032 次握手，实测只有 0.3 MB/s。
    改成每批打包成一个大 tar（默认 48MB），一条连接传一批，
    握手次数降到 ~70 次，速度能到 ~2 MB/s。

断点续传：
    进度记在服务器上的 /tmp/upload-manifest.json，
    断了重跑会跳过已经传好的批。

实测：本机上行 ~0.8 MB/s（这是本机带宽上限，并行也不快）。
"""

import argparse
import json
import os
import posixpath
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.environ.get("TARGET", "hkprod")
REMOTE_ROOT = "/var/lib/huiben/workspace"
MANIFEST = "/tmp/upload-manifest.json"

# 每批打包多���（MB）
BATCH_MB = 48

# 本机的哪些文件夹要传（相对 platform/workspace）
FOLDERS = ["pages", "generated", "uploads", "montages",
           "script_refs", "videos", "video_refs", "video_frames"]


def sh(cmd):
    """跑一条命令。

    ⚠️ subprocess 的 shell=True 遇到 list 时，只有第一个元素会被当成
       命令，剩下的当成 shell 的 $0/$1/$2 —— 也就是说
       subprocess.run(["scp", "a", "b"], shell=True) 等于跑 "scp"，
       参数全丢，而且不报错。
       所以 list 形式必须 shell=False。
    """
    if isinstance(cmd, list):
        return subprocess.run(cmd, capture_output=True, text=True)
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


def make_batches(files):
    """把文件按大小打包成若干批。每批返回 (总大小, [相对路径...])。"""
    batches = []
    cur = []
    cur_size = 0
    limit = BATCH_MB * 1024 * 1024
    for rel, size in files:
        if cur and cur_size + size > limit:
            batches.append((cur_size, cur))
            cur, cur_size = [], 0
        cur.append(rel)
        cur_size += size
    if cur:
        batches.append((cur_size, cur))
    return batches


def send_batch(batch):
    """传一批文件。返回 True 表示成功。"""
    _size, rels = batch
    base = os.path.join(ROOT, "platform", "workspace")

    # tar 里要带目录结构，所以在 workspace 根目录打包，
    # 用相对路径列表（tar -T 从文件读），保留目录前缀。
    listfile = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
    for rel in rels:
        listfile.write(rel + "\n")
    listfile.close()

    # 远端要建哪些目录
    dirs = sorted({posixpath.dirname(posixpath.join(REMOTE_ROOT, rel))
                   for rel in rels})
    mkdirs = " && ".join(f"sudo mkdir -p {d!r}" for d in dirs)

    cmd = (
        f"tar -czf - -C {base!r} -T {listfile.name!r} "
        f"| ssh {TARGET} "
        f"'{mkdirs} && sudo tar -xzf - -C {REMOTE_ROOT!r} && "
        f"sudo chown -R huiben:huiben {REMOTE_ROOT}'"
    )
    r = sh(cmd)
    try:
        os.unlink(listfile.name)
    except OSError:
        pass
    if r.returncode != 0:
        print(f"  ! 批次失败（{len(rels)} 个文件）: {r.stderr.strip()[:200]}")
        return False
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()

    print(f"目标服务器：{TARGET}  ({REMOTE_ROOT})")
    files = local_files()
    done = remote_manifest()

    todo = {rel: size for rel, size in files.items() if done.get(rel) != size}

    total = sum(files.values())
    sent = sum(s for r, s in files.items() if done.get(r) == s)
    print(f"本地共 {len(files)} 个文件，{total/1048576:.0f} MB")
    print(f"服务器已有 {len(files)-len(todo)} 个，{sent/1048576:.0f} MB")
    print(f"要传 {len(todo)} 个，{sum(todo.values())/1048576:.0f} MB")
    if args.check:
        return 0
    if not todo:
        print("全部传完了。")
        return 0

    batches = make_batches(sorted(todo.items()))
    print(f"分成 {len(batches)} 批，每批约 {BATCH_MB}MB，并行 {args.workers} 路\n")

    manifest = dict(done)
    ok_files = 0
    failed = []
    t0 = time.time()
    done_bytes = 0

    with ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(send_batch, b): b for b in batches}
        for i, fut in enumerate(futs, 1):
            bsize, brels = futs[fut]
            try:
                good = fut.result()
            except Exception as exc:
                good = False
                print(f"  ! 异常: {exc}")
            if good:
                # 记进度（这批的文件都算传到了）
                for rel in brels:
                    manifest[rel] = todo[rel]
                ok_files += len(brels)
                done_bytes += bsize
            else:
                failed.extend(brels)

            elapsed = time.time() - t0
            speed = done_bytes / 1048576 / max(elapsed, 0.1)
            left = (sum(todo.values()) - done_bytes) / 1048576
            eta = left / max(speed, 0.01)
            print(f"  [{i}/{len(batches)}] 已传 {done_bytes/1048576:.0f} MB "
                  f"| {speed:.2f} MB/s | 还要 {left:.0f} MB "
                  f"| 预计还要 {eta/60:.0f} 分钟", flush=True)

            # 每批存一次进度，中断也能续
            with tempfile.NamedTemporaryFile("w", suffix=".json",
                                             delete=False) as fh:
                json.dump(manifest, fh)
                tmp = fh.name
            sh(["scp", tmp, f"{TARGET}:{MANIFEST}"])
            os.unlink(tmp)

    print(f"\n传完 {ok_files} 个文件，失败 {len(failed)} 个")
    if failed:
        print("失败的（重跑本脚本会再试）：")
        for rel in failed[:10]:
            print("   ", rel)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
