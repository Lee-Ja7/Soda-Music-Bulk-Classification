"""主窗口：扫描 TXT / 开始导入 / 暂停恢复 / 智能分类 / 报告。

并发模型（修复稳定性问题）：
  - 所有跨线程 UI 更新一律通过 Qt Signal（自动排队到 GUI 线程），不再用裸 list +
    QTimer 轮询，消除竞态。
  - 日志条数上限 MAX_LOG_LINES，防止长时间运行内存无限增长。
  - 耗时操作（客户端检测 / LLM 分类）放后台线程，GUI 不冻结。
  - 空闲时停止轮询 SQLite，降低无谓查询。
"""
from __future__ import annotations

import logging
import os
import re
import sys
import threading

import yaml
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.app_paths import app_dir, config_path  # noqa: E402
ROOT = app_dir()

from src.automation.client_controller import ClientController  # noqa: E402
from src.classifier.tagger import detect_lang, llm_tag  # noqa: E402
from src.database.db_manager import DB  # noqa: E402
from src.fetcher.soda_fetcher import (  # noqa: E402
    extract_playlist_id, fetch_my_playlists, fetch_playlist_songs, save_songs_txt,
)
from src.manager.task_manager import TaskManager  # noqa: E402
from src.parser.song_normalizer import norm_key  # noqa: E402
from src.parser.txt_parser import scan_directory  # noqa: E402

MAX_LOG_LINES = 500


def safe_name(s: str) -> str:
    """歌单名转安全文件名。"""
    return re.sub(r'[\\/:*?"<>|]', "_", str(s or "")).strip() or "未命名"

QSS = """
#root { background:#eef1f8; }
#header { background:#ffffff; border-bottom:1px solid #e8ecf5; }
#brand { color:#121826; font-size:17px; font-weight:700; }
#brand b { color:#3470EE; }
#sub { color:#6b7590; font-size:12px; }
#modePill { background:#f5f7fc; border:1px solid #e8ecf5; border-radius:14px;
  padding:4px 12px; color:#6b7590; font-size:12px; }
QFrame.card { background:#ffffff; border:1px solid #e8ecf5; border-radius:14px; }
#stepNo { background:#eef4ff; color:#3470EE; border-radius:8px;
  min-width:24px; max-width:24px; min-height:24px; max-height:24px;
  font-weight:700; font-size:12px; }
QGroupBox { font-weight:600; border:0; color:#39445b; font-size:13px; }
QListWidget { background:#f5f7fc; border:1px solid #e8ecf5; border-radius:10px;
  font-size:13px; padding:4px; color:#121826; }
QListWidget::item { padding:7px 10px; border-radius:7px; color:#121826; }
QListWidget::item:hover { background:#e3ebfa; color:#121826; }
QListWidget::item:selected { background:#3470EE; color:#ffffff; font-weight:600; }
QPushButton { background:#f5f7fc; color:#39445b; border:0; border-radius:9px;
  padding:9px 16px; font-size:13px; font-weight:600; }
QPushButton:hover { background:#e8ecf5; }
QPushButton:pressed { background:#dfe3ea; }
QPushButton:disabled { color:#a8b1c6; background:#f5f7fc; }
#primary { background:#3470EE; color:#ffffff; }
#primary:hover { background:#2354bd; }
#primary:disabled { background:#a9c0f3; color:#f2f6ff; }
#success { background:#12a594; color:#ffffff; }
#success:hover { background:#0e8d7e; }
#danger { background:#f5f7fc; color:#c0503f; }
QProgressBar { background:#e8ecf5; border:0; border-radius:7px; min-height:14px;
  text-align:center; color:#39445b; font-size:11px; }
QProgressBar::chunk { background:#3470EE; border-radius:7px; }
#curTask { color:#39445b; font-size:13px; font-weight:600; }
#statText { color:#6b7590; font-size:12px; }
#statText b { color:#3470EE; }
QLabel#h2 { color:#121826; font-size:14px; font-weight:700; }
QLineEdit { background:#f5f7fc; border:1px solid #e8ecf5; border-radius:8px;
  padding:7px 10px; font-size:12px; color:#39445b; }
"""


class FuncThread(threading.Thread):
    """通用后台任务：执行 fn()，结果/异常经 signal 回传 GUI 线程。"""

    def __init__(self, fn, on_done, emit_log=None):
        super().__init__(daemon=True)
        self.fn = fn
        self.on_done = on_done
        self.emit_log = emit_log

    def run(self):
        try:
            result, error = self.fn(), None
        except Exception as e:
            result, error = None, e
            if self.emit_log:
                self.emit_log(f"后台任务异常: {e}")
        try:
            self.on_done(result, error)
        except Exception:
            pass


class WorkerThread(threading.Thread):
    """导入线程：按选中分类依次执行；完成/日志/进度全部用信号回传，无轮询标志。"""

    def __init__(self, tm: TaskManager, categories=None, limit=None, *, emit_log, emit_done):
        super().__init__(daemon=True)
        self.tm = tm
        self.categories = categories or ["__ALL__"]
        self.limit = limit
        self._emit_log = emit_log
        self._emit_done = emit_done

    def run(self):
        try:
            for cat in self.categories:
                if self.tm.stopped:
                    break
                self.tm.run(None if cat == "__ALL__" else cat, self.limit)
            self.tm.write_reports(os.path.join(ROOT, self.tm.cfg.get("report_dir", "reports")))
        except Exception as e:
            self._emit_log(f"导入线程异常: {e}")
        finally:
            self._emit_done()


class ImportSelectDialog(QDialog):
    """导入前选择分类（歌单）：勾选 + 全选/全不选，确认后才执行。"""

    def __init__(self, cats: list[tuple[str, int]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择要导入的分类")
        self.resize(380, 340)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("勾选要导入的分类（歌单）："))
        self.listw = QListWidget()
        for name, cnt in cats:
            it = QListWidgetItem(f"{name}　{cnt} 首待处理")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.listw.addItem(it)
        v.addWidget(self.listw, 1)
        row = QHBoxLayout()
        btnAll = QPushButton("全选"); btnAll.clicked.connect(lambda: self._set_all(Qt.Checked))
        btnNone = QPushButton("全不选"); btnNone.clicked.connect(lambda: self._set_all(Qt.Unchecked))
        btnCancel = QPushButton("取消"); btnCancel.clicked.connect(self.reject)
        btnOk = QPushButton("下一步"); btnOk.setObjectName("primary"); btnOk.clicked.connect(self.accept)
        row.addWidget(btnAll); row.addWidget(btnNone); row.addStretch(1)
        row.addWidget(btnCancel); row.addWidget(btnOk)
        v.addLayout(row)

    def _set_all(self, state):
        for i in range(self.listw.count()):
            self.listw.item(i).setCheckState(state)

    def selected_categories(self) -> list[str]:
        out = []
        for i in range(self.listw.count()):
            it = self.listw.item(i)
            if it.checkState() == Qt.Checked:
                out.append(it.text().split("　")[0].strip())
        return out


class MainWindow(QMainWindow):
    logSignal = Signal(str)
    progressSignal = Signal(int, int, str, str)
    statusSignal = Signal(str)
    workerDoneSignal = Signal()
    clientStatusSignal = Signal(object, object)
    classifyDoneSignal = Signal(object, object)
    pullDoneSignal = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.cfg = yaml.safe_load(open(config_path(), encoding="utf-8"))
        self.db = DB(os.path.join(ROOT, self.cfg["db_path"]))
        self.controller = ClientController(self.cfg, log=self.logSignal.emit)
        self.tm = TaskManager(self.cfg, self.db, self.controller, log=self.logSignal.emit)
        self.worker = None
        self._bg_threads: list[FuncThread] = []

        self.setWindowTitle("汽水音乐批量管理助手")
        self.resize(760, 620)
        self._build_ui()

        self.logSignal.connect(self._append_log)
        self.progressSignal.connect(self._on_progress)
        self.statusSignal.connect(self._on_status)
        self.workerDoneSignal.connect(self._on_worker_done)
        self.clientStatusSignal.connect(self._on_client_status)
        self.classifyDoneSignal.connect(self._on_classify_done)
        self.pullDoneSignal.connect(self._on_pull_done)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(1000)
        self._refresh_stats()
        self._client_status_async()

    # ---------- UI ----------

    def _build_ui(self):
        central = QWidget(objectName="root")
        self.setCentralWidget(central)
        v = QVBoxLayout(central)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(12)

        header = QFrame(objectName="header")
        h = QHBoxLayout(header)
        h.setContentsMargins(16, 12, 16, 12)
        title = QLabel("<span id='brand'>汽水音乐 <b>批量管理助手</b></span>")
        title.setTextFormat(Qt.RichText)
        title.setStyleSheet("#brand{color:#121826;font-size:17px;font-weight:700;} #brand b{color:#3470EE;}")
        sub = QLabel("TXT 分类清单 → 汽水音乐分类歌单 · 断点续传 · 本地运行")
        sub.setStyleSheet("color:#6b7590;font-size:12px;")
        self.modePill = QLabel("检测客户端…")
        self.modePill.setObjectName("modePill")
        tw = QVBoxLayout()
        tw.addWidget(title); tw.addWidget(sub); tw.setSpacing(1)
        h.addLayout(tw); h.addStretch(1); h.addWidget(self.modePill)
        v.addWidget(header)

        card0 = QFrame(); card0.setProperty("class", "card")
        card0.setStyleSheet("QFrame{background:#fff;border:1px solid #e8ecf5;border-radius:14px;}")
        g0 = QVBoxLayout(card0); g0.setContentsMargins(16, 12, 16, 14); g0.setSpacing(8)
        lbl0 = QLabel("① 在线拉取歌曲（打开并登录汽水音乐后即可使用）")
        lbl0.setStyleSheet("color:#121826;font-size:14px;font-weight:700;")
        g0.addWidget(lbl0)
        rowL = QHBoxLayout()
        self.linkEdit = QLineEdit()
        self.linkEdit.setPlaceholderText("粘贴汽水分享链接 / 口令 / 纯数字歌单 ID（此方式无需登录）")
        self.btnParseLink = QPushButton("解析链接并导入")
        self.btnParseLink.setObjectName("primary")
        self.btnParseLink.clicked.connect(self._parse_link)
        rowL.addWidget(self.linkEdit, 1); rowL.addWidget(self.btnParseLink)
        g0.addLayout(rowL)
        rowC = QHBoxLayout()
        hint = QLabel("登录汽水音乐客户端后，点右侧按钮自动识别本机歌单（无需 Cookie）")
        hint.setStyleSheet("color:#6b7590;font-size:12px;")
        self.btnMyPls = QPushButton("获取我的歌单"); self.btnMyPls.clicked.connect(self._get_my_playlists)
        rowC.addWidget(hint, 1); rowC.addWidget(self.btnMyPls)
        g0.addLayout(rowC)
        rowP = QHBoxLayout()
        self.playList = QListWidget()
        self.playList.setMinimumHeight(84)
        self.playList.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.btnPullSel = QPushButton("拉取选中歌单"); self.btnPullSel.clicked.connect(self._pull_selected)
        rowP.addWidget(self.playList, 1); rowP.addWidget(self.btnPullSel)
        g0.addLayout(rowP)
        v.addWidget(card0)

        card1 = QFrame(); card1.setProperty("class", "card")
        card1.setStyleSheet("QFrame{background:#fff;border:1px solid #e8ecf5;border-radius:14px;}")
        g1 = QVBoxLayout(card1); g1.setContentsMargins(16, 12, 16, 14); g1.setSpacing(8)
        row1 = QHBoxLayout()
        self.dirEdit = QLabel(os.path.join(ROOT, self.cfg["input_dir"]))
        self.dirEdit.setStyleSheet("color:#39445b;font-size:12px;background:#f5f7fc;border-radius:7px;padding:7px 10px;")
        btnDir = QPushButton("选择目录"); btnDir.clicked.connect(self._pick_dir)
        row1.addWidget(self.dirEdit, 1); row1.addWidget(btnDir)
        g1.addLayout(row1)
        self.catList = QListWidget()
        self.catList.setMinimumHeight(110)
        g1.addWidget(self.catList)
        rowBtn = QHBoxLayout()
        self.btnScan = QPushButton("扫描文件"); self.btnScan.clicked.connect(self._scan)
        self.btnClassify = QPushButton("智能分类"); self.btnClassify.clicked.connect(self._classify)
        self.btnClassify.setToolTip("语种=本地规则；曲风/情绪=LLM（需在 config.yaml 开启并填 Key）")
        btnOpenData = QPushButton("打开数据目录"); btnOpenData.clicked.connect(self._open_data)
        rowBtn.addWidget(self.btnScan); rowBtn.addWidget(self.btnClassify); rowBtn.addStretch(1); rowBtn.addWidget(btnOpenData)
        g1.addLayout(rowBtn)
        v.addWidget(card1)

        card2 = QFrame()
        card2.setStyleSheet("QFrame{background:#fff;border:1px solid #e8ecf5;border-radius:14px;}")
        g2 = QVBoxLayout(card2); g2.setContentsMargins(16, 12, 16, 14); g2.setSpacing(8)
        self.curTask = QLabel("当前任务：—")
        self.curTask.setObjectName("curTask")
        self.progress = QProgressBar(); self.progress.setRange(0, 100); self.progress.setValue(0)
        self.statText = QLabel("总计 <b>0</b> · 成功 <b>0</b> · 失败 <b>0</b> · 跳过 <b>0</b> · 待处理 <b>0</b>")
        self.statText.setTextFormat(Qt.RichText)
        self.statText.setObjectName("statText")
        g2.addWidget(self.curTask)
        g2.addWidget(self.progress)
        g2.addWidget(self.statText)
        row2 = QHBoxLayout()
        self.btnStart = QPushButton("开始导入"); self.btnStart.setObjectName("primary"); self.btnStart.clicked.connect(self._start)
        self.btnPause = QPushButton("暂停"); self.btnPause.clicked.connect(self._pause)
        self.btnResume = QPushButton("恢复"); self.btnResume.clicked.connect(self._resume)
        self.btnStop = QPushButton("停止"); self.btnStop.setObjectName("danger"); self.btnStop.clicked.connect(self._stop)
        self.btnReport = QPushButton("生成报告"); self.btnReport.clicked.connect(self._report)
        for b in (self.btnPause, self.btnResume, self.btnStop):
            b.setEnabled(False)
        row2.addWidget(self.btnStart); row2.addWidget(self.btnPause); row2.addWidget(self.btnResume)
        row2.addWidget(self.btnStop); row2.addStretch(1); row2.addWidget(self.btnReport)
        g2.addLayout(row2)
        v.addWidget(card2, 1)

        card3 = QFrame()
        card3.setStyleSheet("QFrame{background:#fff;border:1px solid #e8ecf5;border-radius:14px;}")
        g3 = QVBoxLayout(card3); g3.setContentsMargins(16, 12, 16, 12)
        lbl = QLabel("运行日志")
        lbl.setStyleSheet("color:#121826;font-size:14px;font-weight:700;")
        g3.addWidget(lbl)
        self.logList = QListWidget(); self.logList.setMinimumHeight(90)
        g3.addWidget(self.logList)
        v.addWidget(card3, 1)

    # ---------- 行为 ----------

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "选择 TXT 目录", os.path.join(ROOT, "data"))
        if d:
            self.cfg["input_dir"] = os.path.relpath(d, ROOT).replace("\\", "/")
            self.dirEdit.setText(d)

    def _log(self, msg: str):
        self.logSignal.emit(msg)

    def _append_log(self, msg: str):
        self.logList.addItem(QListWidgetItem(msg))
        while self.logList.count() > MAX_LOG_LINES:
            item = self.logList.takeItem(0)
            del item
        self.logList.scrollToBottom()

    def _poll(self):
        # 只在有导入任务运行时刷新统计；空闲不查 DB，避免长期空转。
        if self.worker is not None:
            self._refresh_stats()

    def _refresh_stats(self):
        s = self.db.summary()
        self.statText.setText(
            f"总计 <b>{s['total']}</b> · 成功 <b>{s['success']}</b> · 失败 <b>{s['failed']}</b> · "
            f"跳过 <b>{s['skipped']}</b> · 待处理 <b>{s['pending']}</b>")

    def _client_status_async(self):
        t = FuncThread(self.controller.ready, on_done=self.clientStatusSignal.emit)
        self._bg_threads.append(t)
        t.start()

    def _on_client_status(self, result, error):
        if error or not result:
            ok, msg = False, (f"检测失败: {error}" if error else "未知")
        else:
            ok, msg = result
        text = ("● " if ok else "○ ") + str(msg)[:38]
        self.modePill.setText(text)
        self.modePill.setStyleSheet(
            "#modePill{background:#f5f7fc;border:1px solid #e8ecf5;border-radius:14px;"
            "padding:4px 12px;font-size:12px;}" + ("color:#0e8d7e;" if ok else "color:#e8932a;"))

    # ---------- 在线拉取（整合原导出 TXT 工具） ----------

    def _parse_link(self):
        link = self.linkEdit.text().strip()
        if not link:
            QMessageBox.information(self, "提示", "请先粘贴汽水分享链接或歌单 ID")
            return
        self.btnParseLink.setEnabled(False)
        self._log("开始解析分享链接…")
        t = FuncThread(lambda: self._do_parse_link(link),
                       on_done=self.pullDoneSignal.emit, emit_log=self.logSignal.emit)
        self._bg_threads.append(t); t.start()

    def _do_parse_link(self, link: str) -> str:
        # 短链/口令/纯 ID 统一交给 fetch_playlist_songs：内部解析，
        # /s/ 短链失效时会给出明确替代方案提示。
        name, songs = fetch_playlist_songs(link)
        if not songs:
            raise RuntimeError(f"歌单「{name}」为空或接口未返回歌曲，请确认链接有效")
        fname = safe_name(name)
        path = os.path.join(ROOT, self.cfg["input_dir"], f"{fname}.txt")
        save_songs_txt(songs, path)
        added = self.db.upsert_songs(fname, [
            {"title": s["title"], "artist": s["artist"],
             "key": norm_key(s["title"], s["artist"])} for s in songs])
        return f"「{name}」拉取 {len(songs)} 首、新增任务 {added}，已写入 {fname}.txt（点扫描文件可查看）"

    def _get_my_playlists(self):
        self.btnMyPls.setEnabled(False)
        self._log("正在识别我的歌单（本机汽水客户端自动识别）…")
        t = FuncThread(lambda: fetch_my_playlists(),
                       on_done=self.pullDoneSignal.emit, emit_log=self.logSignal.emit)
        self._bg_threads.append(t); t.start()

    def _pull_selected(self):
        items = self.playList.selectedItems()
        if not items:
            QMessageBox.information(
                self, "提示",
                "请先点「获取我的歌单」→ 在列表中选中要拉取的歌单。\n"
                "拉取公开歌单可直接用上方分享链接方式（无需登录）。")
            return
        pls = [{"id": it.data(Qt.UserRole), "name": it.text()}
               for it in items if it.data(Qt.UserRole)]
        self.btnPullSel.setEnabled(False)
        self._log(f"开始拉取 {len(pls)} 个歌单…")
        t = FuncThread(lambda: self._do_pull_playlists(pls),
                       on_done=self.pullDoneSignal.emit, emit_log=self.logSignal.emit)
        self._bg_threads.append(t); t.start()

    def _do_pull_playlists(self, pls: list[dict]) -> str:
        parts, added_total = [], 0
        for p in pls:
            name, songs = fetch_playlist_songs(p["id"])
            if not songs:
                parts.append(f"「{name}」0 首（空/无权限）")
                continue
            fname = safe_name(name)
            save_songs_txt(songs, os.path.join(ROOT, self.cfg["input_dir"], f"{fname}.txt"))
            added = self.db.upsert_songs(fname, [
                {"title": s["title"], "artist": s["artist"],
                 "key": norm_key(s["title"], s["artist"])} for s in songs])
            added_total += added
            parts.append(f"「{name}」{len(songs)} 首（新增 {added}）")
        return "拉取完成：" + "，".join(parts) + f"，共新增任务 {added_total}"

    def _on_pull_done(self, result, error):
        for b in (self.btnParseLink, self.btnMyPls, self.btnPullSel):
            b.setEnabled(True)
        if error:
            QMessageBox.warning(self, "拉取失败", str(error))   # 明确提示失败原因
            self._log(f"[拉取失败] {error}")
            return
        self._log(str(result))
        self._refresh_stats()
        if isinstance(result, dict) and "playlists" in result:
            # 我的歌单（含本机识别来源）→ 填入待选区
            pls, note = result["playlists"], str(result.get("source", ""))
            self.playList.clear()
            for p in pls:
                label = p.get("name") or f"歌单 {p['id']}"
                it = QListWidgetItem(f"{label}　{p.get('count', 0) or '?'} 首")
                it.setData(Qt.UserRole, p["id"])
                self.playList.addItem(it)
            self._log(f"已识别 {len(pls)} 个歌单（{note}）。"
                      "选中后点「拉取选中歌单」；名称在拉取时自动获取")

    def _scan(self):
        input_dir = os.path.join(ROOT, self.cfg["input_dir"])
        files = scan_directory(input_dir, self.cfg.get("assume_order", "artist_first"))
        self.catList.clear()
        total = 0
        if not files:
            self._log("目录中没有 TXT 文件")
            return
        for pf in files:
            if pf.error:
                self.catList.addItem(f"⚠ {pf.category}（读取失败：{pf.error}）")
                continue
            entries = [{"title": s["title"], "artist": s["artist"],
                        "key": norm_key(s["title"], s["artist"])} for s in pf.songs]
            n_new = self.db.upsert_songs(pf.category, entries)   # 单事务批量，替代逐条查询
            total += len(pf.songs)
            extra = f"，新增 {n_new}" if n_new != len(pf.songs) else ""
            self.catList.addItem(f"{pf.category}　{len(pf.songs)} 首{extra}"
                                 + (f"　⚠ {len(pf.unparseable)} 行无法解析" if pf.unparseable else ""))
        self.catList.addItem(f"—— 共 {len(files)} 个分类 / {total} 首 ——")
        self._log(f"扫描完成：{len(files)} 个分类，共 {total} 首")
        self._refresh_stats()

    def _classify(self):
        tasks = self.db.all_tasks()
        if not tasks:
            QMessageBox.information(self, "提示", "请先扫描文件")
            return
        self.btnClassify.setEnabled(False)
        t = FuncThread(lambda: self._do_classify(tasks),
                       on_done=self.classifyDoneSignal.emit, emit_log=self.logSignal.emit)
        self._bg_threads.append(t)
        t.start()

    def _do_classify(self, tasks):
        llm_cfg = self.cfg.get("llm") or {}
        use_llm = bool(llm_cfg.get("enabled") and (llm_cfg.get("api_key") or "").strip())
        songs = [{"id": t["id"], "title": t["song_name"], "artist": t["artist"]} for t in tasks]
        self.logSignal.emit(f"开始分类 {len(songs)} 首（语种=本地规则）…")
        if use_llm:
            self.logSignal.emit("曲风/情绪将调用 LLM 打标…")
            try:
                songs = llm_tag(songs, llm_cfg)
            except Exception as e:
                self.logSignal.emit(f"LLM 打标失败，仅完成语种分类：{e}")
                use_llm = False
        # 语种始终由本地规则兜底（llm_tag 未启用时也要写入）
        for s in songs:
            if not s.get("lang"):
                s["lang"] = detect_lang(s.get("title", ""), s.get("artist", ""))
            self.db.set_tags(s["id"], s.get("lang", ""), s.get("genre", ""), s.get("mood", ""))
        langs: dict[str, int] = {}
        for s in songs:
            langs[s.get("lang", "")] = langs.get(s.get("lang", ""), 0) + 1
        return langs, use_llm

    def _on_classify_done(self, result, error):
        self.btnClassify.setEnabled(True)
        if error or not result:
            self.logSignal.emit(f"分类失败: {error}")
            QMessageBox.warning(self, "智能分类失败", str(error or "无结果"))
            return
        langs, use_llm = result
        summary = "、".join(f"{k} {v}首" for k, v in sorted(langs.items(), key=lambda x: -x[1]))
        self.logSignal.emit("分类完成：" + summary)
        self._refresh_stats()
        nl = chr(10)
        if not use_llm:
            msg = nl.join([
                f"语种分类完成（共 {sum(langs.values())} 首）：",
                summary,
                "",
                "说明：本次仅按本地规则标注「语种」，看不到曲风/情绪变化属正常。",
                "如需曲风/情绪，请在 config.yaml 中设置 llm.enabled: true 并填写 api_key，",
                "保存后重启应用再点「智能分类」。"])
            QMessageBox.information(self, "智能分类完成", msg)
        else:
            QMessageBox.information(self, "智能分类完成",
                                    "分类完成（语种 + 曲风/情绪）：" + summary)

    def _start(self):
        if self.worker:
            return
        cats = self.db.category_counts()
        if not cats:
            QMessageBox.information(self, "提示", "没有待处理歌曲，请先扫描文件或在线拉取")
            return
        # 交互一：选择导入哪些分类（歌单）
        dlg = ImportSelectDialog(cats, self)
        if dlg.exec() != QDialog.Accepted:
            self._log("已取消导入")
            return
        selected = dlg.selected_categories()
        if not selected:
            QMessageBox.information(self, "提示", "未选择任何分类")
            return
        total = sum(n for name, n in cats if name in selected)
        # 交互二：确认是否执行导入
        ret = QMessageBox.question(
            self, "确认导入",
            f"已选 {len(selected)} 个分类 / 约 {total} 首待处理。\n\n确认开始导入？",
            QMessageBox.Yes | QMessageBox.No)
        if ret != QMessageBox.Yes:
            self._log("已取消导入")
            return
        limit = None
        if len(selected) == 1:
            ret2 = QMessageBox.question(
                self, "小批量试运行",
                f"是否先对「{selected[0]}」试运行 20 首？（否=直接全量）",
                QMessageBox.Yes | QMessageBox.No)
            limit = 20 if ret2 == QMessageBox.Yes else None
        all_names = [c for c, _ in cats]
        categories = ["__ALL__"] if len(selected) == len(all_names) else selected
        self.tm = TaskManager(self.cfg, self.db, self.controller, log=self.logSignal.emit)
        self.tm.set_progress_cb(lambda cur, total, cat, song: self.progressSignal.emit(cur, total, cat, song))
        self.tm.set_status_cb(lambda text: self.statusSignal.emit(text))
        self.worker = WorkerThread(self.tm, categories, limit,
                                   emit_log=self.logSignal.emit, emit_done=self.workerDoneSignal.emit)
        self.worker.start()
        self._set_running(True)
        self._log(f"导入启动：{len(categories)} 个分类{'，小批量 20 首' if limit else ''}")

    def _on_worker_done(self):
        self.worker = None
        self._set_running(False)
        self._refresh_stats()
        self._client_status_async()

    def _pause(self):
        if self.tm:
            self.tm.pause(); self.btnPause.setEnabled(False); self.btnResume.setEnabled(True)

    def _resume(self):
        if self.tm:
            self.tm.resume(); self.btnPause.setEnabled(True); self.btnResume.setEnabled(False)

    def _stop(self):
        if self.tm:
            self.tm.stop()

    def _set_running(self, running: bool):
        self.btnStart.setEnabled(not running)
        self.btnScan.setEnabled(not running)
        self.btnClassify.setEnabled(not running)
        self.btnPause.setEnabled(running)
        self.btnResume.setEnabled(False)
        self.btnStop.setEnabled(running)

    def _on_progress(self, cur, total, cat, song):
        self.progress.setValue(int(cur / total * 100) if total else 0)
        self.curTask.setText(f"当前任务：{cat}　|　{song}　({cur}/{total})")

    def _on_status(self, text):
        self._log(text)

    def _report(self):
        self.tm.write_reports(os.path.join(ROOT, self.cfg.get("report_dir", "reports")))
        QMessageBox.information(self, "报告", f"已生成到 {self.cfg.get('report_dir', 'reports')}/ 目录")

    def _open_data(self):
        os.startfile(os.path.join(ROOT, "data"))

    def closeEvent(self, e):
        if self.worker:
            self.tm.stop()
            self.worker.join(timeout=5)
            self.worker = None
        for t in list(self._bg_threads):
            if t.is_alive():
                t.join(timeout=2)
        self.db.close()
        super().closeEvent(e)


def run_gui():
    os.makedirs(os.path.join(app_dir(), "logs"), exist_ok=True)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(os.path.join(app_dir(), "logs", "application.log"), encoding="utf-8"),
                                  logging.StreamHandler()])
    app = QApplication(sys.argv)
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(QSS)
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    run_gui()
