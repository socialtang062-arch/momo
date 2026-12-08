#!/usr/bin/env python3
"""把 platform/data 里的元数据传到服务器。

用法：
    python3 deploy/upload_meta.py

传的东西：
    hub.db              主数据库（绘本、账号、分享页）
    projects.json       绘本项目
    script_versions.json 分镜脚本版本
    saved_prompts.json  存过的提示词
    generated_meta/     生成图的元数据

⚠️ 传之前要先把服务器上的服务停掉：
    hub.db 用的是 SQLite，正在写的时候拷过去会得到半个坏库。
    所以这个脚本自己会先停服务、传、完再启动。

⚠️ 本地也要先停掉本机的服务（8777 端口那个），
    否则 hub.db-wal 里的内容还没落盘。
    脚本会检查并在需要时提醒你。
"""

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.environ.get("TARGET", "hkprod")
REMOTE_DATA = "/var/lib/huiben/data"

# 要传的（相对 platform/data）
ITEMS = ["hub.db", "projects.json", "script_versions.json",
         "saved_prompts.json", "generated_meta.json", "generated_meta",
         "users.json", "video_meta", "share_pages"]


def sh(cmd):
    if isinstance(cmd, list):
        return subprocess.run(cmd, capture_output=True, text=True)
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def local_port_busy():
    """本机 8777 是不是还开着服务。"""
    r = sh("lsof -ti tcp:8777 2>/dev/null")
    return bool(r.stdout.strip())


def main():
    base = os.path.join(ROOT, "platform", "data")

    # 只传真实存在的
    items = [i for i in ITEMS if os.path.exists(os.path.join(base, i))]
    if not items:
        print("没有要传的东西。")
        return 1
    print("要传：", ", ".join(items))

    if local_port_busy():
        print("\n⚠️  本机 8777 端口还有服务在跑。")
        print("    SQLite 还在写 hub.db，现在拷可能拷到半个坏库。")
        print("    先停掉本机服务再跑这个脚本。")
        print("    （你本地那个服务用 ./start_platform.sh 起的，Ctrl-C 掉）")
        return 2

    # 1) 停服务器上的服务
    print("\n[1/3] 停服务器上的服务")
    sh(f"ssh {TARGET} 'sudo systemctl stop huiben'")
    # 确认停了
    st = sh(f"ssh {TARGET} 'systemctl is-active huiben'")
    print("     huiben:", st.stdout.strip() or "stopped")

    # 2) 传
    print("\n[2/3] 传元数据")
    listfile = "/tmp/_meta_list.txt"
    with open(listfile, "w") as fh:
        for i in items:
            fh.write(i + "\n")
    cmd = (f"tar -czf - -C {base!r} -T {listfile!r} "
           f"| ssh {TARGET} "
           f"'sudo mkdir -p {REMOTE_DATA!r} && "
           f"sudo tar -xzf - -C {REMOTE_DATA!r} && "
           f"sudo chown -R huiben:huiben {REMOTE_DATA}'")
    r = sh(cmd)
    os.unlink(listfile)
    if r.returncode != 0:
        print("     传输失败:", r.stderr.strip()[:300])
        sh(f"ssh {TARGET} 'sudo systemctl start huiben'")
        return 1
    print("     传完了")

    # 3) 核对大小 + 启动服务
    print("\n[3/3] 核对并启动服务")
    ok = True
    for i in items:
        local_size = (os.path.getsize(os.path.join(base, i))
                       if os.path.isfile(os.path.join(base, i)) else None)
        chk = sh(f"ssh {TARGET} 'stat -c %s {REMOTE_DATA}/{i} 2>/dev/null'")
        remote_size = int(chk.stdout.strip()) if chk.stdout.strip().isdigit() else None
        if local_size is None:
            print(f"     {i}: 目录，远端 {remote_size} 字节")
            continue
        if local_size != remote_size:
            print(f"     ✗ {i}: 本地 {local_size} != 远端 {remote_size}")
            ok = False
        else:
            print(f"     ✓ {i}: {local_size} 字节")

    sh(f"ssh {TARGET} 'sudo systemctl start huiben'")
    time.sleep(5)
    st = sh(f"ssh {TARGET} 'systemctl is-active huiben'")
    print("     huiben:", st.stdout.strip())

    if not ok:
        print("\n大小对不上！不要用这个数据。")
        return 1
    print("\n✅ 元数据传完了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
