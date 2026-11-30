"""汽水音乐在线拉取：分享链接解析 + 歌单歌曲拉取（对齐 go-music-dl / music-lib 实现）。

链接解析（与 music-lib/soda 的 extractPlaylistID 一致）：
  1. 文本直取：纯数字 ID、playlist_id=、/playlist/、URL 解码后重试
  2. 短链（https://qishui.douyin.com/s/xxxx/）：GET 分享页跟随重定向，
     从最终 URL 与页面数据（如 "_ROUTER_DATA" 中的 playlist_id）提取
歌单详情（与 music-lib/soda 的 fetchPlaylistDetail 一致）：
  - 主链路：/luna/pc/playlist/detail（LunaPC UA + x-luna-* 头，count=100 分页）
  - 回退：同接口 web 参数（浏览器 UA，aid=386088&cnt=20），公开歌单无需登录
诚实边界：
  - 拉取失败时给出明确中文原因，不静默、不伪造成功。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.qishui.com"
UA_WEB = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36")
UA_PC = "LunaPC/3.3.0(359450208)"
CLIENT_DATA_DIR = os.path.expandvars(r"%APPDATA%\SodaMusic")

_ID_PATS = [re.compile(p) for p in (
    r"(?:^|[?&])playlist_id=(\d+)",
    r"(?:^|[?&])playlistId=(\d+)",
    r"\"playlist_id\"\s*:\s*\"?(\d+)\"?",
    r"\"playlistId\"\s*:\s*\"?(\d+)\"?",
    r"(?:/|%2f)playlist(?:/|%2f)(\d+)",
    r"playlist/(\d+)",
)]


def extract_playlist_id(text: str) -> str:
    """文本直接提取歌单 ID；短链 /s/xxxx 无法直取，返回空由分享页解析兜底。"""
    text = str(text or "").strip()
    if text.isdigit() and "/" not in text:
        return text
    cands = [text]
    try:
        d = urllib.parse.unquote(text)
        if d != text:
            cands.append(d)
    except Exception:
        pass
    for c in cands:
        for p in _ID_PATS:
            m = p.search(c)
            if m:
                return m.group(1)
    return ""


# ---------- HTTP ----------

def _web_headers() -> dict:
    return {"User-Agent": UA_WEB, "Referer": "https://qishui.douyin.com/"}


def _pc_headers() -> dict:
    return {"User-Agent": UA_PC,
            "x-luna-background-type": "foreground",
            "x-luna-is-background-req": "0",
            "x-luna-is-local-user": "1"}


def _get(url: str, headers: dict, timeout: int = 30) -> tuple[str, bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.geturl(), resp.read()


def fetch_share_page(link: str) -> tuple[str, str]:
    """GET 分享短链，返回（最终 URL, 页面文本）。"""
    url, body = _get(str(link).strip(), _web_headers())
    return url, body.decode("utf-8", "replace")


def resolve_playlist_id(link: str) -> str:
    """短链/口令/链接 → 歌单 ID。文本直取失败时请求分享页提取。

    实测说明：/s/ 短链在 Web 端常返回 404（仅汽水 App 内可解析），
    失败时给出替代方案提示。
    """
    pid = extract_playlist_id(link)
    if pid:
        return pid
    try:
        final_url, body = fetch_share_page(link)
    except Exception as e:
        raise RuntimeError(f"分享链接访问失败：{e}")
    pid = extract_playlist_id(final_url) or extract_playlist_id(body)
    if not pid:
        if "404" in body[:300]:
            raise RuntimeError(
                "该 /s/ 短链在 Web 端已失效（仅汽水 App 内可解析）。\n"
                "请改用：① 点「获取我的歌单」（客户端登录后自动识别，含喜欢列表）；"
                "② 粘贴 https://www.qishui.com/playlist/<数字ID> 或纯数字歌单 ID")
        raise RuntimeError(
            "分享页中未找到歌单 ID：请确认分享的是歌单（而非单曲），"
            "或改用 https://www.qishui.com/playlist/<数字ID> 形式的链接")
    return pid


# ---------- 歌单详情 ----------

def _detail_url_pc(pid: str, cursor: str, count: int = 100) -> str:
    return (f"{API}/luna/pc/playlist/detail?playlist_id={pid}"
            f"&cursor={urllib.parse.quote(str(cursor or '0'))}&count={count}")


def _detail_url_web(pid: str, cursor: str = "0", cnt: int = 20) -> str:
    return (f"{API}/luna/pc/playlist/detail?playlist_id={pid}"
            f"&cursor={urllib.parse.quote(str(cursor or '0'))}&cnt={cnt}"
            f"&aid=386088&device_platform=web&channel=pc_web")


def _parse_detail(data: dict) -> tuple[str, list[dict], str, object]:
    """统一解析 detail 响应 →（歌单名, 歌曲, next_cursor, has_more）。"""
    d = data.get("data") if isinstance(data.get("data"), dict) else data
    pl = d.get("playlist") or {}
    name = str(pl.get("title") or pl.get("name") or "")
    songs: list[dict] = []
    for m in d.get("media_resources") or []:
        if m.get("type") != "track":
            continue
        t = ((m.get("entity") or {}).get("track_wrapper") or {}).get("track") or {}
        title = str(t.get("name") or t.get("title") or "").strip()
        artist = "、".join(a.get("name", "") for a in (t.get("artists") or [])
                           if a.get("name")).strip()
        if title:
            songs.append({"title": title, "artist": artist})
    cursor = str(d.get("next_cursor") or "")
    has_more = d.get("has_more", d.get("has_more_page"))
    return name, songs, cursor, has_more


def _detail_once(url: str, headers: dict) -> tuple[str, list[dict], str, object]:
    _, body = _get(url, headers)
    data = json.loads(body.decode("utf-8", "replace"))
    status = data.get("status_code")
    if status not in (0, None):
        msg = str((data.get("status_info") or {}).get("status_msg") or "")
        raise RuntimeError(f"汽水接口返回错误（status_code={status}）{msg}".strip())
    return _parse_detail(data)


def fetch_playlist_songs(playlist_id_or_link: str) -> tuple[str, list[dict]]:
    """链接 / 口令 / ID →（歌单名, [{title, artist}...]）。

    PC 分页接口优先；首页失败自动回退 web 参数（公开歌单无需登录）。
    短链 /s/xxxx 会先经 resolve_playlist_id 解析。
    """
    pid = extract_playlist_id(playlist_id_or_link)
    if not pid:
        pid = resolve_playlist_id(playlist_id_or_link)
    name = f"歌单{pid}"
    songs: list[dict] = []
    seen_keys: set[tuple[str, str]] = set()
    cursor, seen_cursors, pages, use_web = "", set(), 0, False
    while pages < 30:
        url = _detail_url_web(pid, cursor) if use_web else _detail_url_pc(pid, cursor)
        headers = _web_headers() if use_web else _pc_headers()
        try:
            nname, page_songs, ncursor, has_more = _detail_once(url, headers)
        except RuntimeError:
            if not use_web and pages == 0:
                use_web = True          # PC 参数被风控 → 回退 web 公开参数
                continue
            raise
        except Exception as e:
            if not use_web and pages == 0:
                use_web = True
                continue
            raise RuntimeError(f"拉取歌单失败：{e}")
        pages += 1
        if nname and not name.startswith("歌单"):
            name = nname
        elif nname and len(songs) == 0:
            name = name if name != f"歌单{pid}" else nname
        for s in page_songs:
            key = (s["title"], s["artist"])
            if key not in seen_keys:
                seen_keys.add(key)
                songs.append(s)
        if not ncursor or ncursor in seen_cursors or has_more in (False, 0, "0"):
            break
        seen_cursors.add(ncursor)
        cursor = ncursor
    if not songs:
        raise RuntimeError(f"歌单「{name}」没有拉到歌曲：可能歌单为空、链接失效或接口风控，请稍后重试")
    return name, songs


# ---------- 本机汽水客户端识别（登录即可用，无需手动 Cookie） ----------

def detect_local_client() -> tuple[str, list[dict]]:
    """从本机汽水客户端 Local Storage（leveldb，明文可读、不受 Cookies 文件锁定）
    识别登录用户 ID 与其浏览过的歌单（含喜欢列表）。

    返回 (user_id, [{id, name?, source}])。未装客户端/未登录时抛 RuntimeError。
    歌单名称多数未知，拉取时接口会返回真实名；「XX喜欢的音乐」单独识别。
    """
    ls_dir = os.path.join(CLIENT_DATA_DIR, "Local Storage", "leveldb")
    if not os.path.isdir(ls_dir):
        raise RuntimeError("未找到本机汽水客户端数据（%APPDATA%\\SodaMusic）："
                           "请安装并登录汽水音乐 Windows 客户端")
    data = b""
    for f in sorted(os.listdir(ls_dir)):
        if f.endswith((".ldb", ".log")):
            try:
                data += open(os.path.join(ls_dir, f), "rb").read()
            except Exception:
                continue
    if not data:
        raise RuntimeError("汽水客户端本地数据为空：请启动客户端并登录后重试")
    user_ids = re.findall(rb"useRequestCache:playlists:(\d{10,})", data)
    seen: list[str] = []
    for m in re.finditer(rb"useRequestCache:playlist_detail:(\d{10,})", data):
        pid = m.group(1).decode()
        if pid not in seen:
            seen.append(pid)
    # 名称解析不可靠 → 留空，拉取时接口会返回真实名
    pls = [{"id": pid, "name": "", "count": 0, "source": "local_cache"}
           for pid in seen]
    uid = user_ids[-1].decode() if user_ids else ""
    if not pls:
        raise RuntimeError("已找到汽水客户端，但本地缓存中没有歌单记录："
                           "请在客户端中打开过歌单（或喜欢列表）后重试")
    return uid, pls


def fetch_my_playlists() -> dict:
    """获取"我的歌单"：本机汽水客户端 Local Storage 识别，无需 Cookie。"""
    uid, pls = detect_local_client()
    # 喜欢列表通常名称为空 → 拉取时接口返回真实名
    return {"playlists": pls, "source": f"本机客户端识别（user_id={uid}）"}


# ---------- TXT 写入 ----------

def save_songs_txt(songs: list[dict], path: str) -> int:
    import os
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for s in songs:
            line = f"{s['artist']} - {s['title']}" if s.get("artist") else s["title"]
            f.write(line + "\n")
            n += 1
    return n
