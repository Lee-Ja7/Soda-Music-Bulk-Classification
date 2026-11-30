"""汽水音乐批量管理助手 - 入口。

用法：
    python main.py            启动 GUI
    python main.py --check    自检（配置/依赖/数据目录）
"""
from __future__ import annotations

import argparse
import os
import sys

from src.app_paths import app_dir, resource_dir, config_path

ROOT = app_dir()
sys.path.insert(0, ROOT)
sys.path.insert(0, resource_dir())

REQUIRED_DIRS = ["data/input", "data/database", "data/backup", "logs", "reports", "docs"]


def ensure_dirs():
    for d in REQUIRED_DIRS:
        os.makedirs(os.path.join(ROOT, d), exist_ok=True)


def self_check() -> int:
    print("== 汽水音乐批量管理助手 自检 ==")
    ensure_dirs()
    ok = True
    try:
        import yaml
        cfg = yaml.safe_load(open(config_path(), encoding="utf-8"))
        print("[OK] 配置加载:", cfg.get("input_dir"))
    except Exception as e:
        print("[FAIL] 配置:", e); ok = False
    for mod in ("PySide6", "pywinauto", "yaml"):
        try:
            __import__(mod); print(f"[OK] 依赖 {mod}")
        except ImportError:
            print(f"[FAIL] 依赖 {mod} 未安装（pip install -r requirements.txt）"); ok = False
    from src.database.db_manager import DB
    from src.parser.txt_parser import scan_directory
    db = DB(os.path.join(ROOT, cfg["db_path"]))
    print("[OK] SQLite 就绪:", cfg["db_path"], "当前任务数:", db.summary()["total"])
    files = scan_directory(os.path.join(ROOT, cfg["input_dir"]))
    print(f"[INFO] TXT 分类文件: {len(files)} 个")
    from src.automation.window_detector import is_client_ready
    ready, msg = is_client_ready(cfg)
    print(("[OK] " if ready else "[WARN] ") + msg)
    print("== 自检完成 ==" if ok else "== 存在失败项 ==")
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="汽水音乐批量管理助手")
    parser.add_argument("--check", action="store_true", help="自检")
    args = parser.parse_args()
    ensure_dirs()
    if args.check:
        sys.exit(self_check())
    from gui.main_window import run_gui
    run_gui()


if __name__ == "__main__":
    main()
