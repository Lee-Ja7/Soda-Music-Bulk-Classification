"""SQLite 任务库：状态机、断点续传、重复检测。

线程安全设计（修复跨线程访问崩溃）：
  - 每个线程持有独立连接（threading.local），杜绝 "SQLite objects created in a
    thread can only be used in that same thread" 异常。
  - 写操作统一走进程内 RLock 串行化；WAL 模式让读写并发、降低锁竞争。
  - close() 关闭所有线程的连接，且只应在 worker 结束后调用。
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime

STATUSES = ("PENDING", "SEARCHING", "MATCHED", "ADDING", "SUCCESS", "FAILED", "SKIPPED")


class DB:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._conns_lock = threading.Lock()
        self._all_conns: list[sqlite3.Connection] = []
        conn = self._conn()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              category TEXT NOT NULL,
              song_name TEXT NOT NULL,
              artist TEXT NOT NULL,
              norm_key TEXT NOT NULL,
              matched_song TEXT DEFAULT '',
              match_score REAL DEFAULT 0,
              status TEXT DEFAULT 'PENDING',
              retry_count INTEGER DEFAULT 0,
              error_message TEXT DEFAULT '',
              lang TEXT DEFAULT '',
              genre TEXT DEFAULT '',
              mood TEXT DEFAULT '',
              updated_at TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_norm ON tasks(category, norm_key);
            CREATE INDEX IF NOT EXISTS idx_status ON tasks(status);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
            """
        )
        conn.commit()

    # ---------- 连接管理 ----------

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
            with self._conns_lock:
                self._all_conns.append(conn)
        return conn

    def close(self):
        with self._conns_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass

    # ---------- 写入 ----------

    def upsert_song(self, category: str, title: str, artist: str, norm_key: str) -> int | None:
        """同分类同 norm_key 已存在则返回已存在的 id（去重），否则插入并返回新 id。"""
        with self._write_lock:
            conn = self._conn()
            cur = conn.execute(
                "INSERT OR IGNORE INTO tasks(category, song_name, artist, norm_key, status, updated_at)"
                " VALUES(?,?,?,?, 'PENDING', ?)",
                (category, title, artist, norm_key, self._now()),
            )
            conn.commit()
            if cur.rowcount:
                return cur.lastrowid
            row = conn.execute(
                "SELECT id FROM tasks WHERE category=? AND norm_key=?", (category, norm_key)
            ).fetchone()
            return row["id"] if row else None

    def upsert_songs(self, category: str, items: list[dict]) -> int:
        """批量插入：单事务 + INSERT OR IGNORE。返回实际新增数量。"""
        if not items:
            return 0
        added = 0
        with self._write_lock:
            conn = self._conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                now = self._now()
                for it in items:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO tasks(category, song_name, artist, norm_key, status, updated_at)"
                        " VALUES(?,?,?,?, 'PENDING', ?)",
                        (category, it["title"], it["artist"], it["key"], now),
                    )
                    added += cur.rowcount
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return added

    def set_status(self, task_id: int, status: str, *, matched_song: str | None = None,
                   match_score: float | None = None, error: str | None = None):
        assert status in STATUSES
        fields, values = ["status=?", "updated_at=?"], [status, self._now()]
        if matched_song is not None:
            fields.append("matched_song=?"); values.append(matched_song)
        if match_score is not None:
            fields.append("match_score=?"); values.append(match_score)
        if error is not None:
            fields.append("error_message=?"); values.append(error)
        values.append(task_id)
        with self._write_lock:
            conn = self._conn()
            conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id=?", values)
            conn.commit()

    def bump_retry(self, task_id: int, error: str):
        with self._write_lock:
            conn = self._conn()
            conn.execute(
                "UPDATE tasks SET retry_count=retry_count+1, error_message=?, updated_at=? WHERE id=?",
                (error, self._now(), task_id),
            )
            conn.commit()

    def set_tags(self, task_id: int, lang: str, genre: str, mood: str):
        with self._write_lock:
            conn = self._conn()
            conn.execute(
                "UPDATE tasks SET lang=?, genre=?, mood=?, updated_at=? WHERE id=?",
                (lang, genre, mood, self._now(), task_id),
            )
            conn.commit()

    # ---------- 读取 ----------

    def pending_tasks(self, category: str | None = None, limit: int | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM tasks WHERE status IN ('PENDING','FAILED','SEARCHING','MATCHED','ADDING')"
        args: list = []
        if category:
            sql += " AND category=?"; args.append(category)
        sql += " ORDER BY id"
        if limit:
            sql += " LIMIT ?"; args.append(int(limit))
        return self._conn().execute(sql, args).fetchall()

    def retryables(self, category: str | None = None, max_retry: int = 3) -> list[sqlite3.Row]:
        sql = "SELECT * FROM tasks WHERE status='FAILED' AND retry_count<?"
        args: list = [max_retry]
        if category:
            sql += " AND category=?"; args.append(category)
        return self._conn().execute(sql + " ORDER BY id", args).fetchall()

    def retry_count_of(self, task_id: int) -> int:
        row = self._conn().execute(
            "SELECT retry_count FROM tasks WHERE id=?", (task_id,)
        ).fetchone()
        return row["retry_count"] if row else 0

    def exists_norm(self, category: str, norm_key: str) -> bool:
        return self._conn().execute(
            "SELECT 1 FROM tasks WHERE category=? AND norm_key=?", (category, norm_key)
        ).fetchone() is not None

    def get_task(self, task_id: int):
        return self._conn().execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    def summary(self) -> dict:
        rows = self._conn().execute(
            "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
        ).fetchall()
        by_status = {r["status"]: r["n"] for r in rows}
        total = sum(by_status.values())
        return {"total": total, "by_status": by_status,
                "success": by_status.get("SUCCESS", 0),
                "failed": by_status.get("FAILED", 0),
                "skipped": by_status.get("SKIPPED", 0),
                "pending": by_status.get("PENDING", 0)}

    def all_tasks(self) -> list[sqlite3.Row]:
        return self._conn().execute("SELECT * FROM tasks ORDER BY category, id").fetchall()

    def category_counts(self) -> list[tuple[str, int]]:
        """各分类的待处理任务数（含失败可重试），供导入前分类多选。"""
        rows = self._conn().execute(
            "SELECT category, COUNT(*) AS n FROM tasks WHERE status IN "
            "('PENDING','FAILED','SEARCHING','MATCHED','ADDING') "
            "GROUP BY category ORDER BY category"
        ).fetchall()
        return [(r["category"], r["n"]) for r in rows]

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
