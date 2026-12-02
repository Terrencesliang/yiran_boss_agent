"""把仓库里的工作台文件同步到运行目录（单向，仓库是唯一源）。

用法：
    python recruitment-workbench/sync-live.py            # 同步到默认运行目录
    python recruitment-workbench/sync-live.py --dry-run  # 只看会改动哪些文件
    python recruitment-workbench/sync-live.py --target D:\\BOSS直聘\\recruitment-workbench

只复制 git 跟踪的文件，不会删除运行目录里的 .runtime 等本地数据。
"""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_TARGET = Path(r"D:\BOSS直聘\recruitment-workbench")


def tracked_files():
    result = subprocess.run(["git", "ls-files", HERE.name], cwd=REPO,
                            capture_output=True, text=True, encoding="utf-8")
    if result.returncode != 0:
        sys.exit("需要先安装 git，并在仓库内运行")
    return [line for line in result.stdout.splitlines() if line.strip()]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    target = args.target.resolve()
    if not target.is_dir():
        sys.exit(f"目标目录不存在：{target}")

    changed, python_changed = [], False
    for rel in tracked_files():
        source = REPO / rel
        if not source.is_file():
            continue
        destination = target / Path(rel).relative_to(HERE.name)
        if destination.is_file() and destination.read_bytes() == source.read_bytes():
            continue
        changed.append(rel)
        python_changed = python_changed or source.suffix == ".py"
        if not args.dry_run:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)

    if not changed:
        print(f"已是最新：{target}")
        return
    print(("将更新 " if args.dry_run else "已更新 ") + f"{len(changed)} 个文件 -> {target}")
    for rel in changed:
        print("  ", rel)
    if python_changed:
        print("提示：改动了 Python 文件，需要重启工作台才生效。")


if __name__ == "__main__":
    main()
