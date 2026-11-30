"""歌曲标签分类器（集成原"汽水音乐标签分类器"）。

语种：本地 Unicode 规则判定，零成本离线。
形态（曲风/情绪）：调用 OpenAI 兼容 LLM 批量打标；未启用时留空。
"""
from __future__ import annotations

import json
import re
import urllib.request

DEFAULT_LANG_TAGS = ["华语", "英语", "日语", "韩语", "粤语", "纯音乐", "其他"]

_CANTONESE_CHARS = re.compile(r"[嘅咗啲喺冇佢嘢咁嗰唔睇攞俾]")
_INSTRUMENTAL = re.compile(r"纯音乐|instrumental|伴奏|纯音|bgm|inst\.?|off ?vocal|karaoke|演奏版", re.IGNORECASE)
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_LATIN = re.compile(r"[a-zA-Z]")


def detect_lang(title: str, artist: str = "") -> str:
    t = f"{title or ''} {artist or ''}"
    if _INSTRUMENTAL.search(t):
        return "纯音乐"
    if _KANA.search(t):
        return "日语"
    if _HANGUL.search(t):
        return "韩语"
    if _CANTONESE_CHARS.search(t):
        return "粤语"
    if _HAN.search(t):
        return "华语"
    if _LATIN.search(t):
        return "英语"
    return "其他"


def llm_tag(songs: list[dict], cfg: dict, lang_tags: list[str] | None = None) -> list[dict]:
    """对 [{title, artist, ...}] 批量打曲风/情绪标签，返回同列表（就地更新 genre/mood）。

    cfg: llm 段配置（base_url/model/api_key/batch_size/genre_tags/mood_tags）
    """
    genre_tags = cfg.get("genre_tags") or ["流行", "摇滚", "民谣", "说唱", "电子", "国风", "R&B", "轻音乐", "古典", "爵士", "其他"]
    mood_tags = cfg.get("mood_tags") or ["治愈", "燃", "伤感", "放松", "欢快", "孤独", "浪漫", "励志", "其他"]
    batch = max(1, int(cfg.get("batch_size") or 12))
    api_key = (cfg.get("api_key") or "").strip()
    base_url = (cfg.get("base_url") or "").strip()
    if not api_key or not base_url:
        raise ValueError("LLM 未配置 base_url 或 api_key")

    lang_tags = lang_tags or DEFAULT_LANG_TAGS
    for s in songs:
        s["lang"] = detect_lang(s.get("title", ""), s.get("artist", ""))

    for i in range(0, len(songs), batch):
        chunk = songs[i:i + batch]
        listing = "\n".join(f"{k + 1}. 《{s['title']}》 - {s.get('artist', '')}" for k, s in enumerate(chunk))
        prompt = (
            "你是音乐标签助手。为每首歌各选一个「曲风」和一个「情绪」。\n"
            f"曲风只能选：{'、'.join(genre_tags)}\n"
            f"情绪只能选：{'、'.join(mood_tags)}\n"
            '只返回JSON数组：[{"i":1,"genre":"流行","mood":"治愈"}]\n\n' + listing
        )
        try:
            payload = json.dumps({
                "model": cfg.get("model") or "deepseek-chat",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2, "max_tokens": 1400,
            }).encode("utf-8")
            req = urllib.request.Request(
                base_url, data=payload,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {api_key}"},
                method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            content = data["choices"][0]["message"]["content"]
            m = re.search(r"\[[\s\S]*\]", content)
            if m:
                for item in json.loads(m.group(0)):
                    k = int(item.get("i", 0)) - 1
                    if 0 <= k < len(chunk):
                        chunk[k]["genre"] = _fit(item.get("genre"), genre_tags)
                        chunk[k]["mood"] = _fit(item.get("mood"), mood_tags)
        except Exception as e:  # 打标失败不阻塞导入主流程
            for s in chunk:
                s.setdefault("genre", "")
                s.setdefault("mood", "")
            chunk[-1]["tag_error"] = str(e)
    return songs


def _fit(v, allowed: list[str]) -> str:
    v = str(v or "").strip()
    if v in allowed:
        return v
    for a in allowed:
        if v and a.find(v) >= 0:
            return a
    return ""
