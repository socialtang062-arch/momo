"""Send the files that are already on the disk to the object storage.

Useful after turning COS on for a server that already has books on it:
the existing pictures and videos are sent up, so nothing is lost.

Usage:
    python3 -m platform.migrate_to_cos            # send everything
    python3 -m platform.migrate_to_cos --check    # only show what would go
    python3 -m platform.migrate_to_cos --delete    # also empty the disk
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from platform import config, storage_service

# The folders that hold the media files, and the kind each one is.
FOLDERS = [
    ("pages", config.PAGES_DIR),
    ("generated", config.GENERATED_DIR),
    ("uploads", config.UPLOAD_DIR),
    ("script_refs", config.SCRIPT_REFS_DIR),
    ("montages", config.MONTAGE_DIR),
    ("videos", config.VIDEOS_DIR),
]


def collect():
    """Every media file, as (path, project_id, size)."""
    items = []
    for kind, base in FOLDERS:
        if not os.path.isdir(base):
            continue
        for entry in sorted(os.listdir(base)):
            folder = os.path.join(base, entry)
            if os.path.isdir(folder):
                # The folder of one book.
                project_id = entry
                for name in sorted(os.listdir(folder)):
                    path = os.path.join(folder, name)
                    if os.path.isfile(path):
                        items.append((path, project_id, kind))
            else:
                # The shared folder (no book).
                path = folder
                if os.path.isfile(path):
                    items.append((path, "", kind))
    return items


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="only show what would be sent")
    parser.add_argument("--delete", action="store_true",
                        help="delete the local copy after sending it")
    args = parser.parse_args()

    if not storage_service.cos_enabled():
        print("COS 没开。请先在 .env 里填上 COS_SECRET_ID / COS_SECRET_KEY / "
              "COS_BUCKET。")
        return 1

    print(f"目标：{storage_service.cos_bucket()} "
          f"（{storage_service.cos_region()}）")
    print(f"访问地址：{storage_service.cos_public_url()}")
    print()

    items = collect()
    total = sum(size for _p, _id, _k, size in
                [(p, i, k, os.path.getsize(p)) for p, i, k in items
                 if os.path.isfile(p)])
    print(f"要搬的文件：{len(items)} 个，共 {total / 1024 / 1024:.1f} MB")

    if args.check:
        print("\n加 --check 去掉即为正式搬移。")
        return 0

    sent = 0
    failed = 0
    freed = 0
    for path, project_id, kind in items:
        if not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        if storage_service.upload(path, project_id):
            sent += 1
            if args.delete:
                try:
                    os.remove(path)
                    freed += size
                except OSError:
                    pass
        else:
            failed += 1
            print(f"  ! 失败：{path}")

    print(f"\n搬完了：{sent} 个成功，{failed} 个失败")
    if args.delete:
        print(f"本地释放了 {freed / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
