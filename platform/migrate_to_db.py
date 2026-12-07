"""Move the metadata of the JSON files into the database.

The files stay where they are (nothing is deleted), so the move can be
undone by simply pointing DATABASE_URL back at "files".

Usage:
    python3 -m platform.migrate_to_db          # copy into the database
    python3 -m platform.migrate_to_db --check  # only show what would move
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from platform import config, db


# The old file -> the namespace it becomes.
SPLIT_FILES = []


def _read_json(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        print(f"  ! 读不了 {path}: {exc}")
        return None


def collect():
    """Every document that should move, as {namespace: {key: value}}."""
    plan = {}
    plan[db.NS_SESSIONS] = {}

    # The projects file holds three things: the books, their sessions and
    # the shares.
    projects = _read_json(os.path.join(config.DATA_DIR, "projects.json"))
    if isinstance(projects, dict):
        plan[db.NS_PROJECTS] = {"books": projects.get("projects") or []}
        # Every book keeps its own session document.
        for pid, session in (projects.get("sessions") or {}).items():
            plan[db.NS_SESSIONS][pid] = session
        plan[db.NS_SHARES] = {"shares": projects.get("shares") or []}

    # The accounts file holds the users and the signing secret.
    users = _read_json(os.path.join(config.DATA_DIR, "users.json"))
    if isinstance(users, dict):
        plan[db.NS_USERS] = {"users": users.get("users") or []}
        plan[db.NS_SECRET] = {"secret": users.get("secret") or ""}

    # The saved prompt templates.
    prompts = _read_json(os.path.join(config.DATA_DIR, "saved_prompts.json"))
    if isinstance(prompts, list):
        plan[db.NS_SAVED_PROMPTS] = {"presets": prompts}
    elif isinstance(prompts, dict):
        plan[db.NS_SAVED_PROMPTS] = {"presets": prompts.get("presets") or []}

    # The script versions live in one file that already holds one entry
    # per book, so it becomes a single document.
    versions = _read_json(os.path.join(config.DATA_DIR, "script_versions.json"))
    if isinstance(versions, dict):
        plan[db.NS_SCRIPT_VERSIONS] = {"all": versions}
    elif isinstance(versions, list):
        plan[db.NS_SCRIPT_VERSIONS] = {"all": {"": versions}}

    # The image and video records: one file per book.
    for name, namespace in [("generated_meta", db.NS_GENERATED_META),
                            ("video_meta", db.NS_VIDEO_META)]:
        folder = os.path.join(config.DATA_DIR, name)
        if os.path.isdir(folder):
            for entry in sorted(os.listdir(folder)):
                if not entry.endswith(".json"):
                    continue
                data = _read_json(os.path.join(folder, entry))
                if data is None:
                    continue
                key = os.path.splitext(entry)[0]
                plan.setdefault(namespace, {})[key] = data
        # The old shared file (one document for every book).
        data = _read_json(os.path.join(config.DATA_DIR, f"{name}.json"))
        if data is None:
            continue
        plan.setdefault(namespace, {})["__shared__"] = data

    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="only show what would move")
    args = parser.parse_args()

    print(f"目标数据库：{db.backend()}")
    if db.backend() == "sqlite":
        print(f"  SQLite 文件：{db.sqlite_path()}")
    else:
        print(f"  {db.database_url()}")

    plan = collect()
    total = 0
    print("\n要搬的数据：")
    for namespace, docs in sorted(plan.items()):
        size = len(json.dumps(docs, ensure_ascii=False))
        print(f"  {namespace:20} {len(docs):4} 个文档  {size/1024:8.1f} KB")
        total += len(docs)

    if not total:
        print("\n没有数据要搬。")
        return 0

    if args.check:
        print(f"\n合计 {total} 个文档。加 --check 去掉即为正式搬移。")
        return 0

    print(f"\n开始搬移 {total} 个文档…")
    db.init()
    moved = 0
    for namespace, docs in plan.items():
        for key, value in docs.items():
            if value in (None, {}, []):
                continue
            db.put(namespace, key, value)
            moved += 1
    print(f"搬完了：{moved} 个文档。")

    # A quick check: read one of them back.
    books = db.get(db.NS_PROJECTS, "books", [])
    print(f"检查：读回 {len(books)} 本绘本。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
