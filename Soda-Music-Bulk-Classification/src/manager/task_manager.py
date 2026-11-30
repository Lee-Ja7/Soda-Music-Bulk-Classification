"""任务调度：队列、状态机、重试、断点续传、报告。

每首歌曲 = 一个子任务。状态流转：
PENDING -> SEARCHING -> MATCHED -> ADDING -> SUCCESS / FAILED / SKIPPED
"""
from __future__ import annotations

import csv
import json
import os
import random
import threading
import time

from src.automation.client_controller import ClientController, NOT_VERIFIED
from src.matcher import song_matcher
from src.parser.song_normalizer import norm_key


class TaskManager:
    def __init__(self, cfg: dict, db, controller: ClientController | None = None, log=print):
        self.cfg = cfg
        self.db = db
        self.ctl = controller or ClientController(cfg, log=log)
        self.log = log
        # 用 Event 替代裸 bool：stop/pause 由 GUI 线程写、worker 线程读，需线程安全。
        self._stop_evt = threading.Event()
        self._pause_evt = threading.Event()
        self.progress_cb = None          # fn(current, total, category, title)
        self.status_cb = None            # fn(text)

    def set_progress_cb(self, fn):
        self.progress_cb = fn

    def set_status_cb(self, fn):
        self.status_cb = fn

    def stop(self):
        self._stop_evt.set()
        self._pause_evt.clear()   # 唤醒正在 pause 等待的线程

    def pause(self):
        self._pause_evt.set()

    def resume(self):
        self._pause_evt.clear()

    @property
    def stopped(self) -> bool:
        return self._stop_evt.is_set()

    @property
    def paused(self) -> bool:
        return self._pause_evt.is_set()

    # ---------- 主循环 ----------

    def run(self, category: str | None = None, limit: int | None = None):
        try:
            ok, msg = self.ctl.ready()
        except Exception as e:
            ok, msg = False, f"客户端检测异常: {e}"
        if self.status_cb:
            self.status_cb(msg)
        if not ok:
            self.log(f"中止：{msg}")
            return

        tasks = self.db.pending_tasks(category, limit)
        total = len(tasks)
        self.log(f"待处理 {total} 首" + (f"（分类：{category}）" if category else ""))
        for i, t in enumerate(tasks, 1):
            if self.stopped:
                self.log("任务已停止（进度已保存，可断点续传）")
                break
            # Event.wait 阻塞而非忙轮询；stop 会 clear pause_evt 唤醒本线程。
            while self._pause_evt.is_set() and not self._stop_evt.is_set():
                self._pause_evt.wait(0.2)
            if self.progress_cb:
                self.progress_cb(i, total, t["category"], f"{t['artist']} - {t['song_name']}")
            self._run_one(t)
            self._sleep_interval()

    def _run_one(self, t):
        tid, cat = t["id"], t["category"]
        title, artist = t["song_name"], t["artist"]
        try:
            self.db.set_status(tid, "SEARCHING")
            keyword = self.cfg.get("search_format", "{title} {artist}").format(title=title, artist=artist)
            candidates = self.ctl.search(keyword)
            result = song_matcher.match(title, artist, candidates)
            self.db.set_status(tid, "MATCHED", matched_song=json.dumps(candidates[:5], ensure_ascii=False),
                               match_score=result.score)

            if result.decision != "ADD":
                self.db.set_status(tid, "SKIPPED", error=result.reason)
                self.log(f"[跳过] {artist} - {title}：{result.reason}")
                return

            # 确保歌单存在（创建能力待 probe 实测启用）
            r = self.ctl.create_playlist(cat)
            if r == NOT_VERIFIED:
                self.db.set_status(tid, "SKIPPED", error="歌单创建/添加操作尚未实测启用（见可行性报告）")
                return

            if not self.ctl.open_playlist(cat):
                self.db.set_status(tid, "FAILED", error="无法打开目标歌单")
                return

            added = self.ctl.add_current_song_to_playlist(cat)
            if added == "SUCCESS":
                self.db.set_status(tid, "SUCCESS", matched_song=f"{candidates[0]['title']} - {candidates[0]['artist']}" if candidates else "")
                self.log(f"[成功] {artist} - {title}")
            elif added == "ALREADY":
                self.db.set_status(tid, "SUCCESS", matched_song="已存在")
                self.log(f"[已存在] {artist} - {title}")
            else:
                self.db.set_status(tid, "FAILED", error=f"添加失败({added})")
        except Exception as e:
            self.db.bump_retry(tid, str(e))
            retry_cap = int(self.cfg.get("max_retry", 3))
            # 通过 DB 方法读取，避免直接触碰 db.conn（跨线程连接不安全）。
            if self.db.retry_count_of(tid) >= retry_cap:
                self.db.set_status(tid, "FAILED", error=f"重试耗尽: {e}")
            else:
                self.db.set_status(tid, "PENDING", error=f"临时错误将重试: {e}")
            self.log(f"[异常] {artist} - {title}: {e}")

    def _sleep_interval(self):
        lo = float(self.cfg.get("interval_min", 1.5))
        hi = float(self.cfg.get("interval_max", 3.0))
        # 可被 stop 立即中断，避免停止后仍空等 1.5~3 秒。
        self._stop_evt.wait(random.uniform(lo, hi))

    # ---------- 报告 ----------

    def write_reports(self, report_dir: str):
        os.makedirs(report_dir, exist_ok=True)
        tasks = self.db.all_tasks()
        buckets = {"success.csv": ["SUCCESS"], "failed.csv": ["FAILED"], "skipped.csv": ["SKIPPED"]}
        for fname, statuses in buckets.items():
            with open(os.path.join(report_dir, fname), "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["分类", "歌名", "歌手", "状态", "匹配评分", "失败原因", "更新时间"])
                for t in tasks:
                    if t["status"] in statuses:
                        w.writerow([t["category"], t["song_name"], t["artist"], t["status"],
                                    f"{t['match_score']:.2f}", t["error_message"], t["updated_at"]])
        s = self.db.summary()
        with open(os.path.join(report_dir, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
        rate = (s["success"] / s["total"] * 100) if s["total"] else 0
        self.log(f"报告已生成：成功 {s['success']} / 失败 {s['failed']} / 跳过 {s['skipped']}（成功率 {rate:.1f}%）")
