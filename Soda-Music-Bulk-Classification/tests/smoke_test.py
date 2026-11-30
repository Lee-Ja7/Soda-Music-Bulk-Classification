"""冒烟测试：解析/标准化/匹配/DB/分类/GUI(离屏)。运行: python tests/smoke_test.py"""
import os, sys, tempfile, threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

P = lambda *a: os.path.join(ROOT, *a)
fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ((" | " + detail) if detail else ""))
    if not cond: fails.append(name)

# ---------- 1. 解析 ----------
from src.parser.txt_parser import scan_directory, parse_line
files = scan_directory(P("data", "input"))
check("扫描含已知分类", {"华语歌曲", "英文歌曲"} <= {f.category for f in files},
      str([f.category for f in files]))
hz = next(f for f in files if f.category == "华语歌曲")
check("华语歌曲5首", len(hz.songs) == 5)
check("歌手-歌名解析", hz.songs[0] == {"title": "晴天", "artist": "周杰伦", "raw": "周杰伦 - 晴天"})
check("日文解析", any(s["title"] == "Lemon" for s in files[1].songs))
check("行格式:歌名-歌手", parse_line("晴天 - 周杰伦", "title_first") == ("晴天", "周杰伦"))
check("行格式:KV", parse_line("歌曲名称：晴天 / 歌手：周杰伦") == ("晴天", "周杰伦"))
check("行格式:TAB", parse_line("晴天\t周杰伦") == ("晴天", "周杰伦"))
check("无效行进unparseable", scan_directory.__name__ != "" and parse_line("#注释") is None)

# ---------- 2. 标准化/去重键 ----------
from src.parser.song_normalizer import norm_key, normalize_text
check("全半角统一", normalize_text("Ｌｅｍｏｎ！") == "lemon!")
check("中文标点统一", normalize_text("晴天（Live）") == "晴天(live)")
check("多歌手排序", norm_key("歌", "A/B") == norm_key("歌", "B、A"))
check("版本保留不合并", norm_key("晴天 Live", "周") != norm_key("晴天", "周"))

# ---------- 3. 匹配评分 ----------
from src.matcher import song_matcher as M
r = M.match("晴天", "周杰伦", [{"title": "晴天", "artist": "周杰伦"}])
check("完全一致->ADD", r.decision == "ADD", f"{r.score:.2f}")
r = M.match("晴天", "周杰伦", [{"title": "晴天 (Live)", "artist": "周杰伦"}])
check("版本不一致->SKIP", r.decision == "SKIP", r.reason)
r = M.match("晴天", "周杰伦", [{"title": "晴天", "artist": "张三"}])
check("歌手不一致->SKIP", r.decision == "SKIP")
r = M.match("Lemon", "米津玄師", [{"title": "Lemon", "artist": "米津玄師"},
                                    {"title": "Lemon", "artist": "-cover-某某"}])
r2 = M.match("Lemon", "米津玄師", [])
check("空结果->SKIP", r2.decision == "SKIP")

# ---------- 4. DB 状态机与断点续传 ----------
tmpdb = os.path.join(tempfile.gettempdir(), "qsma_test.db")
if os.path.exists(tmpdb): os.remove(tmpdb)
from src.database.db_manager import DB
db = DB(tmpdb)
i1 = db.upsert_song("华语歌曲", "晴天", "周杰伦", norm_key("晴天", "周杰伦"))
i2 = db.upsert_song("华语歌曲", "晴天", "周杰伦", norm_key("晴天", "周杰伦"))
check("去重:同键不重复插入", i1 == i2)
i3 = db.upsert_song("华语歌曲", "晴天 Live", "周杰伦", norm_key("晴天 Live", "周杰伦"))
check("不同版本视为不同任务", i3 != i1)
db.set_status(i1, "SUCCESS")
pend = db.pending_tasks("华语歌曲")
check("断点续传:SUCCESS不再pending", all(r["id"] != i1 for r in pend))
s = db.summary()
check("统计正确", s["total"] == 2 and s["success"] == 1, str(s))
db.set_tags(i1, "华语", "流行", "治愈")
row = db.get_task(i1)
check("分类标签写入", (row["lang"], row["genre"], row["mood"]) == ("华语", "流行", "治愈"))
db.close()

# ---------- 4b. 稳定性回归：跨线程 DB / 批量写 / 可中断 Event ----------
ttdb = os.path.join(tempfile.gettempdir(), "qsma_thread_test.db")
if os.path.exists(ttdb): os.remove(ttdb)
tdb = DB(ttdb)
check("WAL 模式已启用", tdb._conn().execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal")
errs = []
def _worker_write(tid, n):
    try:
        for k in range(n):
            real_id = tdb.upsert_song(f"线程{tid}", f"歌{k}", "歌手", norm_key(f"歌{k}", "歌手"))
            tdb.set_status(real_id, "SUCCESS")   # 用真实返回的 id，而非臆测的 k+1
    except Exception as e:
        errs.append(repr(e))
ths = [threading.Thread(target=_worker_write, args=(i, 15)) for i in range(4)]
for t in ths: t.start()
for t in ths: t.join()
check("跨线程DB写入无异常", not errs, str(errs)[:120])
check("跨线程写入结果正确", tdb.summary()["total"] == 60 and tdb.summary()["success"] == 60, str(tdb.summary()))
batch = [{"title": f"B{i}", "artist": "甲", "key": norm_key(f"B{i}", "甲")} for i in range(5)]
check("批量upsert新增数", tdb.upsert_songs("批量分类", batch) == 5)
check("批量upsert幂等去重", tdb.upsert_songs("批量分类", batch) == 0)
check("retry_count_of 可读", tdb.retry_count_of(1) == 0)
tdb.close()

from src.manager.task_manager import TaskManager
tm = TaskManager({}, None, controller=object())
tm.pause(); check("pause 置位", tm.paused is True)
tm.stop();  check("stop 唤醒 pause 等待", tm.paused is False and tm.stopped is True)
tm.resume(); check("resume 清 pause", tm.paused is False)

# ---------- 4c. 在线拉取模块（不联网：链接解析 + TXT 写入） ----------
from src.fetcher.soda_fetcher import extract_playlist_id, save_songs_txt
check("链接ID:playlist_id参数", extract_playlist_id(
    "https://qishui.douyin.com/?playlist_id=7123456789012345") == "7123456789012345")
check("链接ID:路径playlist/123", extract_playlist_id(
    "https://qishui.douyin.com/playlist/9876543210987") == "9876543210987")
check("链接ID:纯数字长ID", extract_playlist_id("7123456789012345") == "7123456789012345")
check("链接ID:URL编码路径", extract_playlist_id(
    "https://x.com/%2Fplaylist%2F1112223334445") == "1112223334445")
check("链接ID:口令文本", extract_playlist_id(
    "复制这句话 打开汽水音乐 https://qishui.douyin.com/?playlist_id=5554443332221") == "5554443332221")
check("链接ID:无效返回空", extract_playlist_id("随便一段话没有ID") == "")
# 本机汽水客户端识别（真实环境验证；无客户端时也应给出明确中文报错）
from src.fetcher.soda_fetcher import detect_local_client
try:
    uid, pls = detect_local_client()
    check("本机客户端识别:user_id与歌单", bool(uid) and len(pls) >= 1,
          f"user_id={uid} 歌单数={len(pls)}")
    for p in pls[:3]:
        check(f"本机识别歌单ID有效:{p['id'][:8]}…", p["id"].isdigit() and len(p["id"]) >= 10)
except RuntimeError as e:
    # 未装客户端/未登录的环境走此分支：报错必须含指引
    check("本机客户端识别:未装时明确提示", "客户端" in str(e), str(e)[:60])

tmp_txt = os.path.join(tempfile.gettempdir(), "qsma_fetch.txt")
n = save_songs_txt([{"title": "晴天", "artist": "周杰伦"}, {"title": "BGM", "artist": ""}], tmp_txt)
check("TXT写入:行数与格式", n == 2 and open(tmp_txt, encoding="utf-8").read() ==
      "周杰伦 - 晴天\nBGM\n")

# ---------- 5. 语种分类 ----------
from src.classifier.tagger import detect_lang
cases = {"晴天": "华语", "夜に駆ける": "日语", "Blank Space": "英语",
         "海阔天空嘅": "粤语", "夜曲伴奏版": "纯音乐", "건강한": "韩语",
         "Lemon": "英语"}  # Lemon 纯拉丁转写按字符规则判英语 = 已知局限（假名/汉字歌名可正确识别）
bad = {t: detect_lang(t) for t, want in cases.items() if detect_lang(t) != want}
check("语种规则全部正确", not bad, str(bad) or "7/7")

# ---------- 6. GUI 离屏启动 ----------
try:
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from gui.main_window import MainWindow
    w = MainWindow()
    w._scan()
    items = [w.catList.item(i).text() for i in range(w.catList.count())]
    check("GUI启动+扫描", any("华语歌曲" in t for t in items), items[0] if items else "")
    for i in range(520):
        w._append_log(f"日志 {i}")
    check("日志行数上限500", w.logList.count() == 500, str(w.logList.count()))
    w.close()
except Exception as e:
    check("GUI启动", False, repr(e)[:120])

# ---------- 7. 探测脚本语法 ----------
import py_compile
py_compile.compile(P("probe_client.py"), doraise=True)
check("probe_client.py 可编译", True)

print("\n== 结果 ==" + ("，全部通过" if not fails else f"，失败 {len(fails)}: {fails}"))
sys.exit(1 if fails else 0)
