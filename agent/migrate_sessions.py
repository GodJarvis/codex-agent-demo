"""离线更新旧版 Codex 会话索引，保留原 thread_id 和对话记录。"""

import argparse
import os
import sqlite3
from pathlib import Path


def migrate(home: Path, mode: str, previous: str) -> int:
    old_home = new_home = home
    if mode == "gateway":
        if (not previous or previous.startswith(".") or Path(previous).name != previous
                or previous in {"gateway", "chatgpt"}):
            raise ValueError("请填写旧业务网关的会话子目录名")
        old_home, new_home = home / previous, home / "gateway"
        if old_home.is_symlink() or new_home.is_symlink():
            raise ValueError("会话目录是符号链接，请先核对实际路径")
        if old_home.exists():
            if new_home.exists():
                raise ValueError("新旧会话目录同时存在，请先核对数据卷")
            if any(old_home.iterdir()) and not (old_home / "state_5.sqlite").is_file():
                raise ValueError("旧目录中缺少当前 Codex 版本的会话索引，请核对目录名")
            old_home.rename(new_home)

    if not new_home.is_dir():
        raise FileNotFoundError(new_home)
    index = new_home / "state_5.sqlite"
    if not index.exists() and not any(new_home.glob("*sessions/**/*.jsonl")):
        return 0

    with sqlite3.connect(index.as_uri() + "?mode=rw", uri=True) as db:
        changed = 0
        for thread, provider, path in db.execute("SELECT id, model_provider, rollout_path FROM threads").fetchall():
            new_provider = mode if provider == previous else provider
            new_path = Path(path)
            if old_home != new_home and new_path.is_relative_to(old_home):
                new_path = new_home / new_path.relative_to(old_home)
            if new_provider != provider or str(new_path) != path:
                db.execute("UPDATE threads SET model_provider=?, rollout_path=? WHERE id=?",
                           (new_provider, str(new_path), thread))
                changed += 1
        return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("gateway", "standard"))
    parser.add_argument("old_directory", nargs="?", help="旧业务网关在 CODEX_HOME 下的目录名")
    args = parser.parse_args()
    if (args.mode == "gateway") != bool(args.old_directory):
        parser.error("gateway 需要指定旧目录名，standard 只需指定模式")
    home = Path(os.getenv("CODEX_HOME", ".agent-data/codex")).resolve()
    changed = migrate(home, args.mode, args.old_directory or "gateway")
    print(f"会话索引已更新 {changed} 条")


if __name__ == "__main__":
    main()
